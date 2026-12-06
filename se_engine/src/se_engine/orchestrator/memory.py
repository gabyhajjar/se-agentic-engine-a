"""Local conversation memory: the last turns of each chat, kept in Redis.

One Redis list per Webex thread holds one JSON entry per turn: the user's
message, the bot's final reply, and one short line per tool call made for it.
The newest turns that fit in a character budget are sent with each model call,
so the cost stays flat however long the chat gets, and the router can see what
a short reply ("yes", "the first one") answers.

Earlier turns go to the model as plain user/assistant messages (the replies
only). The data looked up for them goes in a separate reference note on the
system prompt: when the lookups sat inside the bot's own past messages, the
model sometimes copied that form and answered with an invented "lookup"
instead of calling the tool (2 of 189 turns in the first comparison run).
"""

from __future__ import annotations

import json
from typing import Any

from redis.asyncio import Redis

MAX_TURNS_KEPT = 50
TOOL_LINE_CHARS = 400
REPLY_CHARS = 2000
USER_CHARS = 2000


def tool_line(name: str, args: Any, result: Any) -> str:
    """One line per tool call, trimmed: what was asked and what came back."""
    args_text = args if isinstance(args, str) else json.dumps(args, default=str)
    result_text = result if isinstance(result, str) else json.dumps(result, default=str)
    return f"{name} {args_text[:150]} gave: {result_text[:TOOL_LINE_CHARS]}"


def _size(turn: dict[str, Any]) -> int:
    return len(turn.get("user", "")) + len(turn.get("reply", "")) + sum(len(t) for t in turn.get("tools", []))


class LocalMemory:
    def __init__(self, redis: Redis, prefix: str, ttl_seconds: int) -> None:
        self.redis = redis
        self.prefix = prefix
        self.ttl = ttl_seconds

    def _key(self, thread_id: str) -> str:
        return f"{self.prefix}{thread_id}:history"

    async def append(self, thread_id: str, user: str, reply: str, tools: list[str]) -> None:
        entry = {"user": user[:USER_CHARS], "reply": reply[:REPLY_CHARS], "tools": tools}
        key = self._key(thread_id)
        await self.redis.rpush(key, json.dumps(entry, default=str))
        await self.redis.ltrim(key, -MAX_TURNS_KEPT, -1)
        await self.redis.expire(key, self.ttl)

    async def load(self, thread_id: str, budget_chars: int) -> list[dict[str, Any]]:
        """The newest turns whose total size fits the budget, oldest first."""
        raw = await self.redis.lrange(self._key(thread_id), 0, -1)
        turns: list[dict[str, Any]] = []
        for item in raw:
            try:
                turns.append(json.loads(item))
            except (TypeError, ValueError):
                continue
        kept: list[dict[str, Any]] = []
        used = 0
        for turn in reversed(turns):
            size = _size(turn)
            if kept and used + size > budget_chars:
                break
            if not kept and size > budget_chars:
                # The last turn alone is too big: keep it, with its tool lines dropped.
                turn = {**turn, "tools": []}
                size = _size(turn)
            kept.append(turn)
            used += size
        return list(reversed(kept))

    async def clear(self, thread_id: str) -> None:
        await self.redis.delete(self._key(thread_id))


def as_messages(turns: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Earlier turns as plain user/assistant messages: what was said, nothing else."""
    out: list[dict[str, str]] = []
    for turn in turns:
        out.append({"role": "user", "content": turn.get("user", "")})
        out.append({"role": "assistant", "content": turn.get("reply", "") or "(no reply)"})
    return out


def lookups_note(turns: list[dict[str, Any]]) -> str:
    """The data looked up in earlier turns, for the system prompt ("" if none)."""
    lines = [f"- {line}" for turn in turns for line in turn.get("tools", [])]
    if not lines:
        return ""
    return (
        "\n\nReference: data you looked up earlier in this conversation, oldest "
        "first. It may be out of date: to answer, call the tools again. Never "
        "write these lines, or anything like them, in a reply.\n" + "\n".join(lines)
    )


def router_context(turns: list[dict[str, Any]], latest: str, last_n: int = 2) -> str:
    """The router's user message: the last exchanges, then the message to classify."""
    recent = turns[-last_n:]
    if not recent:
        return latest
    parts = ["Earlier in this conversation (oldest first):"]
    for turn in recent:
        parts.append(f"User: {turn.get('user', '')[:500]}")
        parts.append(f"Assistant: {turn.get('reply', '')[:600]}")
    parts.append("")
    parts.append(f"Classify this latest user message: {latest}")
    return "\n".join(parts)
