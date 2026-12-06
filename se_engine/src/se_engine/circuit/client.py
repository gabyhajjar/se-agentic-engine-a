"""In-process CIRCUIT client. Moved from circuit-gateway (P1; HTTP hop removed).

This is the ONLY module that talks to CIRCUIT. Callers import
``se_engine.circuit`` and call ``complete`` / ``complete_internal`` (or build a
``CircuitClient`` directly for tests). The Okta token + chat-completions wrapper,
appkey + session_id injection, ``_extract_session_id``, and retry/backoff/metrics
all live here exactly as the gateway implemented them.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx
import structlog
from redis.asyncio import Redis

from . import metrics
from .config import Settings
from .errors import AuthError, ModelNotAllowed, RateLimited, Upstream
from .schemas import CompleteRequest, CompleteResponse, Message, Usage
from .tokens import TokenManager
from se_engine import telemetry
from se_engine.telemetry import genai

log = structlog.get_logger(__name__)


class CircuitClient:
    # In-call 429 backoff schedule (seconds); ~50s max patience per completion.
    _RATE_LIMIT_BACKOFF = (5, 15, 30)

    def __init__(self, settings: Settings, token_mgr: TokenManager) -> None:
        self.settings = settings
        self.token_mgr = token_mgr
        # Read timeout 120s: reasoning-family deployments (gpt-5*) can sit
        # well past 60s before the first byte on tool-heavy turns.
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=10.0))

    async def aclose(self) -> None:
        await self._http.aclose()

    async def complete(self, req: CompleteRequest) -> CompleteResponse:
        model = req.model or self.settings.DEFAULT_MODEL
        if model not in self.settings.allowed_models:
            raise ModelNotAllowed(model)

        url = (
            f"{self.settings.CIRCUIT_BASE_URL}"
            f"/openai/deployments/{model}/chat/completions"
            f"?api-version={self.settings.CIRCUIT_API_VERSION}"
        )

        user_field: dict[str, str] = {"appkey": self.settings.CIRCUIT_APPKEY}
        if req.session_id is not None:
            user_field["session_id"] = req.session_id
        if req.actor_email is not None:
            user_field["user"] = req.actor_email

        body: dict[str, object] = {
            "messages": [m.model_dump(exclude_none=True) for m in req.messages],
            "user": json.dumps(user_field),
        }
        if req.tools is not None:
            body["tools"] = [t.model_dump(exclude_none=True) for t in req.tools]
        if req.tool_choice is not None:
            body["tool_choice"] = req.tool_choice
        # gpt-5* are reasoning-family deployments: they 400 on `max_tokens`
        # (want `max_completion_tokens`) and on any temperature other than the
        # default — translate/drop instead of failing the call.
        reasoning_family = model.startswith("gpt-5")
        if req.temperature is not None and not reasoning_family:
            body["temperature"] = req.temperature
        if req.max_tokens is not None:
            if reasoning_family:
                # Hidden reasoning tokens draw from the same budget — give
                # 4x headroom so a 2048-token reply cap can't come back empty.
                body["max_completion_tokens"] = max(req.max_tokens * 4, 4096)
            else:
                body["max_tokens"] = req.max_tokens

        # Agentic-AI observability: one `chat <model>` span per completion, with
        # the tier, token usage, finish reason, requested tools and (when
        # content capture is on) the conversation. Headers and the `user` field
        # (appkey, Okta token) are never recorded.
        with genai.chat_span(
            model=model,
            messages=body["messages"],  # type: ignore[arg-type]
            tools=[t.function.name for t in req.tools] if req.tools else None,
            request_id=req.request_id,
            conversation_id=req.session_id,
            actor_email=req.actor_email,
            temperature=body.get("temperature"),  # type: ignore[arg-type]
            max_tokens=body.get("max_tokens") or body.get("max_completion_tokens"),  # type: ignore[arg-type]
            server_address=httpx.URL(self.settings.CIRCUIT_BASE_URL).host or None,
        ) as span:
            start = time.perf_counter()
            error_type: str | None = None
            try:
                resp = await self._post(url, body)
            except RateLimited:
                error_type = "rate_limited"
                metrics.completion_total.labels(model=model, result="rate_limited").inc()
                raise
            except Exception as e:
                error_type = type(e).__name__
                metrics.completion_total.labels(model=model, result="error").inc()
                raise
            finally:
                elapsed = time.perf_counter() - start
                metrics.completion_latency_seconds.labels(model=model).observe(elapsed)
                genai.record_chat_duration(model, elapsed, error_type)

            parsed = self._parse_response(model, req.session_id, resp)
            genai.record_chat_result(
                span,
                request_model=model,
                response_model=parsed.model,
                finish_reason=parsed.finish_reason,
                input_tokens=parsed.usage.prompt_tokens,
                output_tokens=parsed.usage.completion_tokens,
                message=parsed.message.model_dump(exclude_none=True),
            )
            return parsed

    async def _post(self, url: str, body: dict[str, object]) -> httpx.Response:
        """POST with the single-retry rules from the gateway's README §5."""
        token = await self.token_mgr.get()
        headers = {"api-key": token, "Content-Type": "application/json"}

        resp = await self._raw_post(url, headers, body)

        if resp.status_code in (401, 403):
            log.warning("circuit_auth_refresh_retry", status=resp.status_code)
            telemetry.current_span().add_event(
                "circuit.auth_refresh", {"http.response.status_code": resp.status_code}
            )
            token = await self.token_mgr.get(force=True)
            headers["api-key"] = token
            resp = await self._raw_post(url, headers, body)
            if resp.status_code in (401, 403):
                raise AuthError(f"circuit auth failed after refresh: {resp.status_code}")

        # 429: back off and retry inside the call before surfacing. CIRCUIT's
        # small per-model RPM windows recover in seconds; raising on the first
        # 429 killed whole multi-tool turns mid-flight (observed live: one
        # compound governance turn lost its final reply). Retry-After is
        # honored when present; the tenant usually omits it.
        for fallback_delay in self._RATE_LIMIT_BACKOFF:
            if resp.status_code != 429:
                break
            ra = resp.headers.get("Retry-After")
            delay = min(int(ra) if ra and ra.isdigit() else fallback_delay, 60)
            log.warning("circuit_429_backoff", delay=delay)
            # Explainer §8 "the slow checkout": the waits show up as events on
            # the chat span, so the trace says WHY the call took so long.
            telemetry.current_span().add_event(
                "gen_ai.rate_limited",
                {
                    "http.response.status_code": 429,
                    "se.retry_after_s": delay,
                    "se.retry_after_header": ra or "",
                },
            )
            await asyncio.sleep(delay)
            resp = await self._raw_post(url, headers, body)
        if resp.status_code == 429:
            ra = resp.headers.get("Retry-After")
            retry_after = int(ra) if ra and ra.isdigit() else None
            raise RateLimited(retry_after)

        if 500 <= resp.status_code < 600:
            log.warning("circuit_5xx_retry", status=resp.status_code)
            telemetry.current_span().add_event(
                "circuit.retry_5xx", {"http.response.status_code": resp.status_code}
            )
            await asyncio.sleep(0.5)
            resp = await self._raw_post(url, headers, body)
            if 500 <= resp.status_code < 600:
                raise Upstream(resp.status_code, self._scrub(resp.text))

        if resp.status_code >= 400:
            raise Upstream(resp.status_code, self._scrub(resp.text))

        return resp

    def _scrub(self, text: str) -> str:
        """The exact key, whatever form the echo takes (errors.redact covers the field)."""
        key = self.settings.CIRCUIT_APPKEY
        return text.replace(key, "[redacted]") if key else text

    async def _raw_post(
        self, url: str, headers: dict[str, str], body: dict[str, object]
    ) -> httpx.Response:
        try:
            return await self._http.post(url, headers=headers, json=body)
        except httpx.HTTPError as e:
            raise Upstream(0, f"transport: {e}") from e

    def _parse_response(
        self, model: str, request_session_id: str | None, resp: httpx.Response
    ) -> CompleteResponse:
        try:
            data = resp.json()
        except ValueError as e:
            raise Upstream(resp.status_code, f"non-json response: {e}") from e

        # CIRCUIT proxies the OpenAI shape: choices[0].message + usage.
        choices = data.get("choices") or []
        if not choices:
            raise Upstream(resp.status_code, "no choices in response")
        choice = choices[0]
        msg_raw = choice.get("message") or {}
        message = Message(
            role=msg_raw.get("role") or "assistant",
            content=msg_raw.get("content"),
            tool_calls=msg_raw.get("tool_calls"),
        )
        finish_reason = choice.get("finish_reason")

        usage_raw = data.get("usage") or {}
        usage = Usage(
            prompt_tokens=usage_raw.get("prompt_tokens", 0) or 0,
            completion_tokens=usage_raw.get("completion_tokens", 0) or 0,
            total_tokens=usage_raw.get("total_tokens", 0) or 0,
        )

        metrics.completion_total.labels(model=model, result="ok").inc()
        metrics.tokens_total.labels(model=model, kind="prompt").inc(usage.prompt_tokens)
        metrics.tokens_total.labels(model=model, kind="completion").inc(
            usage.completion_tokens
        )

        # session_id: CIRCUIT echoes it nested inside the response `user` field
        # as a JSON-encoded string (matching the shape we sent). The top-level
        # `session_id` key is checked as a forward-compat fallback for other
        # OpenAI-shaped gateways. Finally fall back to the request value.
        session_id = self._extract_session_id(data, request_session_id)

        return CompleteResponse(
            model=data.get("model") or model,
            session_id=session_id,
            message=message,
            finish_reason=finish_reason,
            usage=usage,
        )

    @staticmethod
    def _extract_session_id(
        data: dict[str, Any], request_session_id: str | None
    ) -> str | None:
        """Read CIRCUIT's session_id wherever it actually appears.

        CIRCUIT mirrors the request body's `user` field on the response (the
        same JSON-encoded string we sent up, augmented). The session_id key
        lives inside that string, NOT at the response's top level. We check the
        nested location first, then a hypothetical top-level field (for
        compatibility with other gateways), then finally the request value as
        a fallback.
        """
        user_raw = data.get("user")
        if isinstance(user_raw, str):
            try:
                parsed = json.loads(user_raw)
                echoed = parsed.get("session_id") if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                echoed = None
            if echoed:
                return echoed
        return data.get("session_id") or request_session_id


# ──────────────────────────────────────────────────────────────────────────
# Module-level singleton + public entry points (R4)
#
# R4 GATE (architecture-redesign/03 §4): the Okta token-refresh loop is
# in-process, module-level state. ``get_client`` builds exactly ONE
# ``CircuitClient`` (and thus ONE ``TokenManager`` refresh loop) per process, so
# when P2 folds every CIRCUIT caller into the single ``worker`` process there is
# exactly one refresh loop. Until then each separate caller container holds its
# own singleton — for CIRCUIT that is still one loop per gateway-equivalent, so
# no rate-limit fan-out. To replicate the worker, retire the in-process refresh
# loop and rely solely on the Redis ``token:circuit:access`` key.
# ──────────────────────────────────────────────────────────────────────────

_client: CircuitClient | None = None
_client_lock = asyncio.Lock()


async def get_client() -> CircuitClient:
    """Return the process-wide singleton CircuitClient, building it on first use."""
    global _client
    if _client is None:
        async with _client_lock:
            if _client is None:
                settings = Settings()  # type: ignore[call-arg]  # values from env
                redis = Redis.from_url(settings.REDIS_URL)
                client = CircuitClient(settings, TokenManager(settings, redis))
                client.token_mgr.start_background()
                _client = client
    return _client


async def complete(req: CompleteRequest) -> CompleteResponse:
    """User-facing completion: forwards the request (incl. session_id/tools) as-is."""
    return await (await get_client()).complete(req)


async def complete_internal(req: CompleteRequest) -> CompleteResponse:
    """Stateless internal completion (classifiers/summarizers).

    Strips session_id, actor_email, tools, and tool_choice so an internal call
    can never contaminate a user's conversation memory nor expose tools. The
    session_id CIRCUIT returns is still present on the response but, by contract,
    callers must not persist it onto a user-facing session.
    """
    internal = req.model_copy(
        update={
            "session_id": None,
            "actor_email": None,
            "tools": None,
            "tool_choice": None,
        }
    )
    return await (await get_client()).complete(internal)


async def reset_client() -> None:
    """Tear down the singleton (process shutdown / test isolation)."""
    global _client
    if _client is not None:
        await _client.token_mgr.stop_background()
        await _client.aclose()
        _client = None
