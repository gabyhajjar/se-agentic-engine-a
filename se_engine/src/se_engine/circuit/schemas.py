"""Pydantic request/response models for the CIRCUIT client.

Moved verbatim from circuit-gateway (P1). ``CompleteRequest`` /
``CompleteResponse`` are the in-process call contract; callers build a request
and receive a response (no HTTP hop).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict


class Message(BaseModel):
    model_config = ConfigDict(extra="allow")
    role: Literal["system", "user", "assistant", "tool"]
    content: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None
    name: str | None = None


class ToolFunction(BaseModel):
    name: str
    description: str | None = None
    parameters: dict[str, Any] | None = None


class Tool(BaseModel):
    type: Literal["function"] = "function"
    function: ToolFunction


class CompleteRequest(BaseModel):
    model: str | None = None
    messages: list[Message]
    tools: list[Tool] | None = None
    tool_choice: str | dict[str, Any] | None = None
    session_id: str | None = None
    actor_email: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    request_id: str | None = None


class Usage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class CompleteResponse(BaseModel):
    model: str
    session_id: str | None = None
    message: Message
    finish_reason: str | None = None
    usage: Usage


class ErrorBody(BaseModel):
    code: str
    message: str
    retry_after_seconds: int | None = None


class HealthResponse(BaseModel):
    token_age_seconds: int
    okta_reachable: bool
