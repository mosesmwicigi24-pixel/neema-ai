"""Request-scoped, content-free attribution for Neema turns.

The conversation ledger remains compatible with existing dashboards. The trace
joins individual provider completions, tool activity and the final reply without
logging customer words, identifiers, prompt contents or provider credentials.
Raw input tokens are provider-reported; component byte counts are only a local
measurement of serialized textual context, not token estimates.
"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from inspect import signature
import json
import logging
import time
from uuid import uuid4

_log = logging.getLogger("neema.usage")


@dataclass
class TurnTrace:
    id: str
    channel: str
    kind: str
    purpose: str
    inbound_count: int
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    written_tokens: int = 0
    cost_microusd: int = 0
    requests: int = 0


_trace: ContextVar[TurnTrace | None] = ContextVar("neema_turn_trace", default=None)


def effective_channel(channel: str, key: str | None) -> str:
    # Website sessions intentionally keep the WhatsApp storage shim. Spending
    # and actor reporting must use their actual channel regardless of that shim.
    if channel == "whatsapp" and str(key or "").startswith("web_"):
        return "web"
    return channel or "whatsapp"


def ledger_labels(channel: str, key: str | None, *, public_comment: bool = False,
                  read_only: bool = False, scribe_only: bool = False,
                  purpose: str = "") -> tuple[str, str]:
    channel = effective_channel(channel, key)
    node = f"{channel}:comment" if public_comment else channel
    if read_only or scribe_only or purpose in ("admin", "copilot"):
        actor = purpose if purpose in ("admin", "copilot") else ("scribe" if scribe_only else "preview")
        return f"{actor}:{node}", "tier2-assist"
    if str(purpose or "").startswith("job:"):
        return f"{purpose}:{node}", "tier2-job"
    return node, "tier2-agent"


def current_trace_id() -> str | None:
    trace = _trace.get()
    return trace.id if trace is not None else None


def tracked_turn(func):
    """Scope each asynchronous run_turn, including nested or failed turns."""
    call_signature = signature(func)

    @wraps(func)
    async def wrapped(*args, **kwargs):
        bound = call_signature.bind(*args, **kwargs)
        bound.apply_defaults()
        fields = bound.arguments
        purpose = str(getattr(fields.get("llm"), "purpose", "other") or "other")
        node, workflow = ledger_labels(
            fields.get("channel", "whatsapp"), fields.get("wa_id"),
            public_comment=fields.get("public_comment", False),
            read_only=fields.get("read_only", False),
            scribe_only=fields.get("scribe_only", False), purpose=purpose,
        )
        trace = TurnTrace(str(uuid4()), node, workflow, purpose,
                          len(fields.get("inbound_ids") or ()))
        facts = fields.get("turn_facts")
        if isinstance(facts, dict):
            facts["trace_id"] = trace.id
        token = _trace.set(trace)
        started = time.monotonic()
        outcome = "error"
        reply_bytes = 0
        try:
            result = await func(*args, **kwargs)
            reply_bytes = len(result.encode("utf-8")) if isinstance(result, str) else 0
            outcome = "reply" if reply_bytes else "empty"
            return result
        finally:
            _trace.reset(token)
            review = facts.get("review") if isinstance(facts, dict) else None
            lane = facts.get("intent_lane") if isinstance(facts, dict) else None
            _log.info("turn_usage %s", json.dumps({
                "trace_id": trace.id, "channel": trace.channel, "kind": trace.kind,
                "purpose": trace.purpose, "inbound_count": trace.inbound_count,
                "requests": trace.requests, "calls": trace.calls,
                "input_tokens": trace.input_tokens, "output_tokens": trace.output_tokens,
                "cache_read_tokens": trace.cached_tokens, "cache_write_tokens": trace.written_tokens,
                "estimated_cost_microusd": trace.cost_microusd,
                "elapsed_ms": round((time.monotonic() - started) * 1000),
                "outcome": outcome, "reply_bytes": reply_bytes,
                "review": review if isinstance(review, str) and review in (
                    "pass", "rewritten", "soft", "held", "unowned", "skipped", "guard", "pacing", "intent") else None,
                "intent_lane": lane if isinstance(lane, str) and lane in ("verified_exact_price", "price_lookup", "bounded_product", "verified_pending_check") else None,
            }, separators=(",", ":")))

    return wrapped


def _json_bytes(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8"))


def _text_bytes(value) -> int:
    return len(str(value or "").encode("utf-8"))


def _measure_content(content, counts: dict, *, tool_result: bool = False) -> None:
    if isinstance(content, str):
        counts["tool_result_bytes" if tool_result else "message_text_bytes"] += _text_bytes(content)
        return
    if not isinstance(content, list):
        return
    for block in content:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            counts["tool_result_bytes" if tool_result else "message_text_bytes"] += _text_bytes(block.get("text"))
        elif kind == "tool_result":
            result = block.get("content")
            if isinstance(result, (list, str)):
                _measure_content(result, counts, tool_result=True)
            elif result is not None:
                counts["tool_result_bytes"] += _json_bytes(result)
        elif kind == "tool_use":
            counts["tool_argument_bytes"] += _json_bytes(block.get("input", {}))
        elif kind in ("thinking", "redacted_thinking"):
            counts["thinking_bytes"] += _text_bytes(block.get("thinking") or block.get("data"))
        elif kind in ("image", "document", "video", "audio"):
            # Do not serialize base64 or source URLs into telemetry.
            counts["media_blocks"] += 1


def record_request(model: str, purpose: str, system, messages: list, tools: list) -> None:
    trace = _trace.get()
    if trace is None:
        return
    try:
        counts = {name: 0 for name in ("message_text_bytes", "tool_result_bytes",
                                     "tool_argument_bytes", "thinking_bytes", "media_blocks")}
        for message in messages:
            _measure_content(message.get("content"), counts)
        trace.requests += 1
        _log.info("turn_request %s", json.dumps({
            "trace_id": trace.id, "sequence": trace.requests, "model": model,
            "purpose": purpose, "channel": trace.channel, "kind": trace.kind,
            "message_count": len(messages), "tool_count": len(tools),
            "system_bytes": _json_bytes(system), "tool_schema_bytes": _json_bytes(tools),
            **counts,
        }, separators=(",", ":")))
    except Exception:
        # Measurement must never affect a model call or a customer reply.
        _log.debug("turn request measurement unavailable", exc_info=True)


def record_completion(model: str | None, purpose: str, *, fresh: int, cached: int,
                      written: int, written_1h: int, output: int, usd: float) -> None:
    trace = _trace.get()
    if trace is None:
        return
    try:
        trace.calls += 1
        trace.input_tokens += fresh + cached + written
        trace.output_tokens += output
        trace.cached_tokens += cached
        trace.written_tokens += written
        microusd = round(usd * 1_000_000)
        trace.cost_microusd += microusd
        _log.info("turn_completion %s", json.dumps({
            "trace_id": trace.id, "completion": trace.calls, "model": model,
            "purpose": purpose, "channel": trace.channel, "kind": trace.kind,
            "fresh_input_tokens": fresh, "cache_read_tokens": cached,
            "cache_write_tokens": written, "cache_write_1h_tokens": written_1h,
            "output_tokens": output, "estimated_cost_microusd": microusd,
        }, separators=(",", ":")))
    except Exception:
        _log.debug("turn completion measurement unavailable", exc_info=True)
