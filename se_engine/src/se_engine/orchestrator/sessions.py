"""Session state: Redis hash (hot) + app.sessions row (durable mirror)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

import structlog
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from se_engine.config import Settings

log = structlog.get_logger(__name__)


@dataclass
class Session:
    webex_thread_id: str
    actor_email: str
    actor_user_id: int
    circuit_session_id: str | None = None
    active_prompt: str | None = None
    slots: dict = field(default_factory=dict)
    last_seen: str = ""

    def to_redis_hash(self) -> dict[str, str]:
        import json
        out = {
            "actor_email": self.actor_email,
            "actor_user_id": str(self.actor_user_id),
            "slots_json": json.dumps(self.slots),
            "last_seen": self.last_seen or datetime.now(timezone.utc).isoformat(),
        }
        if self.circuit_session_id:
            out["circuit_session_id"] = self.circuit_session_id
        if self.active_prompt:
            out["active_prompt"] = self.active_prompt
        return out

    @classmethod
    def from_redis_hash(
        cls, thread_id: str, raw: dict[bytes, bytes]
    ) -> "Session | None":
        if not raw:
            return None
        import json
        decoded = {
            (k.decode() if isinstance(k, bytes) else k):
            (v.decode() if isinstance(v, bytes) else v)
            for k, v in raw.items()
        }
        slots = {}
        if "slots_json" in decoded:
            try:
                slots = json.loads(decoded["slots_json"])
            except json.JSONDecodeError:
                pass
        return cls(
            webex_thread_id=thread_id,
            actor_email=decoded.get("actor_email", ""),
            actor_user_id=int(decoded.get("actor_user_id", "0")),
            circuit_session_id=decoded.get("circuit_session_id"),
            active_prompt=decoded.get("active_prompt"),
            slots=slots,
            last_seen=decoded.get("last_seen", ""),
        )


class SessionStore:
    def __init__(
        self,
        settings: Settings,
        redis: Redis,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        self.settings = settings
        self.redis = redis
        self.factory = session_factory

    def _key(self, thread_id: str) -> str:
        return f"{self.settings.SESSION_KEY_PREFIX}{thread_id}"

    async def load_or_create(
        self,
        *,
        thread_id: str,
        actor_email: str,
        actor_user_id: int,
    ) -> Session:
        key = self._key(thread_id)
        raw = await self.redis.hgetall(key)
        session = Session.from_redis_hash(thread_id, raw)
        if session is not None:
            session.actor_email = actor_email
            session.actor_user_id = actor_user_id
            return session

        session = Session(
            webex_thread_id=thread_id,
            actor_email=actor_email,
            actor_user_id=actor_user_id,
            last_seen=datetime.now(timezone.utc).isoformat(),
        )
        await self.save(session)
        await self._mirror_to_db(session)
        return session

    async def save(self, session: Session) -> None:
        session.last_seen = datetime.now(timezone.utc).isoformat()
        key = self._key(session.webex_thread_id)
        await self.redis.hset(key, mapping=session.to_redis_hash())
        # HSET only writes the fields that have a value: a field cleared on the
        # object (circuit_session_id after a reset, active_prompt) must be
        # removed, or the next load brings the old value back.
        cleared = [
            name for name, value in (
                ("circuit_session_id", session.circuit_session_id),
                ("active_prompt", session.active_prompt),
            ) if not value
        ]
        if cleared:
            await self.redis.hdel(key, *cleared)
        await self.redis.expire(key, self.settings.SESSION_TTL_HOURS * 3600)

    async def set_circuit_session_id(self, session: Session, circuit_session_id: str) -> None:
        if session.circuit_session_id == circuit_session_id:
            return
        session.circuit_session_id = circuit_session_id
        await self.save(session)
        await self._mirror_to_db(session)

    async def reset_circuit_session(self, session: Session) -> None:
        """Drop the CIRCUIT server-side session binding: the next completion
        starts a fresh session (losing cross-turn memory, keeping the thread).
        Used when the stored session is poisoned or overgrown — CIRCUIT
        replays its whole history per call, and a malformed stored message
        400s every subsequent completion on the thread forever."""
        session.circuit_session_id = None
        await self.save(session)
        await self._mirror_to_db(session)

    async def _mirror_to_db(self, session: Session) -> None:
        """Upsert into app.sessions. Called on create + prompt transitions."""
        stmt = text(
            """
            INSERT INTO app.sessions
              (webex_thread_id, actor_user_id, circuit_session_id, active_prompt,
               started_at, last_seen)
            VALUES
              (:thread, :user, :circuit, :prompt, now(), now())
            ON CONFLICT (webex_thread_id) DO UPDATE
              SET circuit_session_id = EXCLUDED.circuit_session_id,
                  active_prompt      = EXCLUDED.active_prompt,
                  last_seen          = now()
            """
        )
        try:
            async with self.factory() as db:
                await db.execute(
                    stmt,
                    {
                        "thread": session.webex_thread_id,
                        "user": session.actor_user_id,
                        "circuit": session.circuit_session_id,
                        "prompt": session.active_prompt,
                    },
                )
                await db.commit()
        except Exception as e:
            log.warning("session_mirror_failed", error=str(e))
