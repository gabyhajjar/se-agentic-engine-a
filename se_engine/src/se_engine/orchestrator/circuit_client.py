"""In-process adapter over ``se_engine.circuit`` (P1: HTTP hop to circuit-gateway removed).

The public surface (``CircuitClient`` + ``CircuitResponse`` + ``complete`` /
``complete_internal``) is unchanged so the orchestrator is untouched; only the
transport flips from an HTTP call to the former circuit-gateway to an in-process
call into ``se_engine.circuit``. ``se_engine.circuit`` is now the sole CIRCUIT
client (Okta token + chat-completions + retry/backoff/metrics).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import structlog

from se_engine import circuit as _circuit
from se_engine.circuit import CompleteRequest, CompleteResponse, Message, Tool

from . import metrics
from se_engine.config import Settings
from .errors import CircuitGatewayError, CircuitRateLimited

log = structlog.get_logger(__name__)


@dataclass
class CircuitResponse:
    text: str
    session_id: str | None
    finish_reason: str | None
    model: str
    usage_prompt_tokens: int
    usage_completion_tokens: int
    tool_calls: list[dict[str, Any]] | None = None


class CircuitClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def aclose(self) -> None:
        # The CIRCUIT client is a process-wide singleton owned by se_engine.circuit;
        # tearing it down on adapter close stops its single Okta refresh loop (R4).
        await _circuit.reset_client()

    async def complete_internal(
        self,
        *,
        messages: list[dict[str, Any]],
        model: str | None = None,
        request_id: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> CircuitResponse:
        """One-shot LLM call for internal reasoning — never user-visible.

        Use for prompt classifiers, tool-result summarizers, intent detectors,
        and any other behind-the-scenes LLM step that must NOT contaminate the
        user's conversation memory. Explicitly omits ``session_id``,
        ``actor_email``, ``tools``, and ``tool_choice`` (``se_engine.circuit``'s
        ``complete_internal`` also strips them defensively). The session_id
        CIRCUIT returns is also ignored — callers should not persist it onto any
        user-facing session.
        """
        model_name = model or self.settings.CIRCUIT_DEFAULT_MODEL
        req = CompleteRequest(
            model=model_name,
            messages=[Message(**m) for m in messages],
            temperature=temperature or self.settings.CIRCUIT_TEMPERATURE,
            max_tokens=max_tokens or self.settings.CIRCUIT_MAX_TOKENS,
            request_id=request_id,
            # explicitly omitted: session_id, actor_email, tools, tool_choice
        )
        return await self._invoke(_circuit.complete_internal, req, model_name)

    async def complete(
        self,
        *,
        messages: list[dict[str, Any]],
        model: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        session_id: str | None = None,
        actor_email: str | None = None,
        request_id: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> CircuitResponse:
        model_name = model or self.settings.CIRCUIT_DEFAULT_MODEL
        req = CompleteRequest(
            model=model_name,
            messages=[Message(**m) for m in messages],
            tools=[Tool(**t) for t in tools] if tools is not None else None,
            tool_choice=tool_choice,
            session_id=session_id,
            actor_email=actor_email,
            temperature=temperature or self.settings.CIRCUIT_TEMPERATURE,
            max_tokens=max_tokens or self.settings.CIRCUIT_MAX_TOKENS,
            request_id=request_id,
        )
        return await self._invoke(_circuit.complete, req, model_name)

    async def _invoke(
        self, fn: Any, req: CompleteRequest, model_name: str
    ) -> CircuitResponse:
        start = time.perf_counter()
        try:
            resp: CompleteResponse = await fn(req)
        except _circuit.RateLimited as e:
            raise CircuitRateLimited(e.retry_after) from e
        except _circuit.ModelNotAllowed as e:
            raise CircuitGatewayError(400, "model", str(e)) from e
        except _circuit.AuthError as e:
            raise CircuitGatewayError(502, "auth", str(e)) from e
        except _circuit.Upstream as e:
            raise CircuitGatewayError(e.status or 502, "upstream", str(e)) from e
        except _circuit.CircuitGatewayError as e:  # any other CIRCUIT error
            raise CircuitGatewayError(502, "upstream", str(e)) from e
        finally:
            metrics.circuit_call_latency_seconds.labels(model=model_name).observe(
                time.perf_counter() - start
            )

        prompt_tokens = resp.usage.prompt_tokens
        completion_tokens = resp.usage.completion_tokens
        metrics.circuit_tokens_total.labels(kind="prompt", model=model_name).inc(prompt_tokens)
        metrics.circuit_tokens_total.labels(kind="completion", model=model_name).inc(
            completion_tokens
        )

        return CircuitResponse(
            text=resp.message.content or "",
            session_id=resp.session_id,
            finish_reason=resp.finish_reason,
            model=resp.model,
            usage_prompt_tokens=prompt_tokens,
            usage_completion_tokens=completion_tokens,
            tool_calls=resp.message.tool_calls,
        )
