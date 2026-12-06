"""LLM client abstraction for the Tier 2 agent.

Per the repo guardrails, external services sit behind an interface with a fake so
the suite runs with no network/secrets. `AnthropicLLM` is the real Claude client;
`FakeLLM` replays a scripted sequence of turns so tests can drive a full
sell→confirm→order flow deterministically.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict


@dataclass
class LLMResponse:
    # Raw assistant content blocks (Anthropic shape) to append to the running
    # message list, so a follow-up call sees its own prior tool_use blocks.
    assistant_content: list[dict]
    tool_calls: list[ToolCall] = field(default_factory=list)
    text: str = ""
    stop_reason: str = "end_turn"
    # {input_tokens, output_tokens, cache_read_tokens, cache_write_tokens}
    usage: dict = field(default_factory=dict)


class LLM(Protocol):
    async def complete(
        self, *, system: str | list[str], messages: list[dict], tools: list[dict]
    ) -> LLMResponse: ...


class AgentSystemBlocks(list[str]):
    """Wire-compatible prompt blocks with per-turn aggregate cache labels."""

    def __init__(self, blocks: list[str], rules_dimensions: tuple[str, ...]):
        super().__init__(blocks)
        self.rules_dimensions = rules_dimensions


def _battr(block: Any, attr: str, default=None):
    """Read a field from a block that may be an Anthropic SDK object OR a dict.

    Must NOT use truthiness fallback: a tool_use block's `input` is often {} (a
    no-arg tool), and `{} or block.get(...)` would call .get on an SDK object,
    which has no .get — the exact crash this replaces.
    """
    if isinstance(block, dict):
        return block.get(attr, default)
    return getattr(block, attr, default)


def _blocks_to_response(content: list[Any]) -> LLMResponse:
    """Normalise Anthropic content blocks into an LLMResponse."""
    assistant_content: list[dict] = []
    tool_calls: list[ToolCall] = []
    text_parts: list[str] = []
    for block in content:
        btype = _battr(block, "type")
        if btype == "text":
            t = _battr(block, "text", "") or ""
            text_parts.append(t)
            assistant_content.append({"type": "text", "text": t})
        elif btype == "tool_use":
            _id = _battr(block, "id")
            name = _battr(block, "name")
            inp = _battr(block, "input", {})
            if not isinstance(inp, dict):
                inp = {}
            tool_calls.append(ToolCall(id=_id, name=name, input=inp))
            assistant_content.append({"type": "tool_use", "id": _id, "name": name, "input": inp})
        elif btype in ("thinking", "redacted_thinking"):
            # Passed back UNCHANGED within the turn's tool loop: the newer
            # models bind a thinking block to the conversation that made it,
            # and the next call needs it as it was (its signature included).
            # Never shown to anyone — transcript readers keep to "text".
            if isinstance(block, dict):
                assistant_content.append(dict(block))
            elif btype == "thinking":
                assistant_content.append({"type": "thinking",
                                          "thinking": _battr(block, "thinking", "") or "",
                                          "signature": _battr(block, "signature", "") or ""})
            else:
                assistant_content.append({"type": "redacted_thinking",
                                          "data": _battr(block, "data", "") or ""})
    return LLMResponse(assistant_content=assistant_content, tool_calls=tool_calls,
                       text="".join(text_parts).strip())


# THIS message's notes (runtime._attach_turn_notes) ride on the current user
# message as their own block under this header. They are never stored, so next
# turn that message comes back WITHOUT them — the cache entry worth writing
# ends at the customer's own words, which do come back byte-identical.
TURN_NOTE_HEADER = "[For this message — context from Neema's systems, not the customer's words:]"

_EPHEMERAL = {"type": "ephemeral"}                  # 5-minute TTL (write bills 1.25×)
_EPHEMERAL_1H = {"type": "ephemeral", "ttl": "1h"}  # 1-hour TTL (write bills 2×)


def _cached_system(system: str | list[str]):
    """System blocks with their cache breakpoints.

    A plain STRING (the classifier, drafts, distillation) keeps the original
    shape: one block, one 5-minute breakpoint that caches tools + system
    together (render order is tools→system→messages).

    A LIST is the agent's split form: block 0 is the fleet-shared rules prefix
    — byte-identical for every customer in a market bucket — cached at 1h TTL
    so it survives the quiet gaps BETWEEN customers instead of being re-written
    (~10k tokens at 1.25×) for nearly every conversation. 2× to write once,
    ~0.1× for everyone to read. Later blocks are per-customer and carry no
    marker: the per-conversation breakpoint `_cache_last_message` puts on the
    newest message covers them, and the API requires longer-TTL breakpoints to
    precede shorter ones anyway."""
    if not system:
        return system
    if isinstance(system, str):
        return [{"type": "text", "text": system, "cache_control": _EPHEMERAL}]
    blocks = [{"type": "text", "text": s} for s in system if s]
    if not blocks:
        return ""
    blocks[0] = {**blocks[0], "cache_control": _EPHEMERAL_1H}
    return blocks


def _is_turn_note(block) -> bool:
    return (isinstance(block, dict) and block.get("type") == "text"
            and str(block.get("text") or "").startswith(TURN_NOTE_HEADER))


def _cache_last_message(messages: list[dict]) -> list[dict]:
    """Return a shallow copy of messages with a cache breakpoint on the last
    block, so the whole conversation prefix is cached and read incrementally
    across the tool-call loop. Never mutates the caller's list/blocks."""
    if not messages:
        return messages
    out = list(messages)
    last = dict(out[-1])
    content = last.get("content")
    if isinstance(content, str):
        last["content"] = [{"type": "text", "text": content, "cache_control": _EPHEMERAL}]
    elif isinstance(content, list) and content:
        new_content = list(content)
        new_content[-1] = {**new_content[-1], "cache_control": _EPHEMERAL}
        # A turn's notes are its last block: mark the customer's words before
        # them too, so the NEXT turn — where this message returns without its
        # notes — reads the whole conversation instead of re-writing it.
        if (len(new_content) > 1 and _is_turn_note(new_content[-1])
                and isinstance(new_content[-2], dict)):
            new_content[-2] = {**new_content[-2], "cache_control": _EPHEMERAL}
        last["content"] = new_content
    out[-1] = last
    return out


def _model_params(model: str) -> dict:
    """What each model is asked for beyond the common request. The 5.5 models
    think adaptively by default; their effort is set explicitly: the main
    model keeps `high` (its own default — the same care as today's replies),
    the light model `low` (greetings, thanks, the reviewer's line: it skips
    thinking on simple asks). Older models take nothing extra — Haiku 4.5
    rejects `effort`."""
    m = (model or "").lower()
    if m.startswith("claude-sonnet-5-5"):
        return {"output_config": {"effort": "high"}}
    if m.startswith("claude-haiku-5-5"):
        return {"output_config": {"effort": "low"}}
    return {}


def fallback_model(model: str) -> str | None:
    """The model a trial model falls back to when it refuses a request or
    rejects it (settings.model_fallbacks, "new:old,new:old") — a customer is
    never left unanswered by a model change."""
    from app.core.config import settings
    for pair in (getattr(settings, "model_fallbacks", "") or "").split(","):
        new, _, old = pair.partition(":")
        if new.strip() and old.strip() and new.strip() == (model or "").strip():
            return old.strip()
    return None


def _has_image(content) -> bool:
    if not isinstance(content, list):
        return False
    return any(block.get("type") == "image" or (
        block.get("type") == "tool_result" and _has_image(block.get("content")))
        for block in content if isinstance(block, dict))


def _provider_usage(usage) -> dict:
    breakdown = _battr(usage, "cache_creation")
    written = _battr(usage, "cache_creation_input_tokens", 0) or 0
    w5m = _battr(breakdown, "ephemeral_5m_input_tokens")
    w1h = _battr(breakdown, "ephemeral_1h_input_tokens")
    return {
        "input_tokens": _battr(usage, "input_tokens", 0) or 0,
        "output_tokens": _battr(usage, "output_tokens", 0) or 0,
        "cache_read_tokens": _battr(usage, "cache_read_input_tokens", 0) or 0,
        "cache_write_tokens": written,
        "cache_write_1h_tokens": w1h or 0,
        "cache_write_split_known": (
            written == 0 or (type(w5m) is int and type(w1h) is int
                             and min(w5m, w1h) >= 0 and w5m + w1h == written)
        ),
    }


class AnthropicLLM:
    """Real Claude client (async), with prompt caching + usage capture."""

    def __init__(self, api_key: str, model: str, max_tokens: int = 1024, cache: bool = True,
                 purpose: str = "other"):
        from anthropic import AsyncAnthropic
        self._client = AsyncAnthropic(api_key=api_key)
        self._model = model
        self._max_tokens = max_tokens
        self._cache = cache
        # What this client is buying tokens FOR — the day's spend is metered by
        # it (services/ai_budget.meter): "whatsapp", "comment", "reviewer"…
        self.purpose = purpose

    async def complete(self, *, system: str | list[str], messages: list[dict],
                       tools: list[dict], tool_choice: str | None = None) -> LLMResponse:
        if self._cache:
            sys_param = _cached_system(system)
        elif isinstance(system, str):
            sys_param = system
        else:
            sys_param = [{"type": "text", "text": s} for s in system if s]
        msgs = _cache_last_message(messages) if self._cache else messages
        kw: dict = {}
        if tools and tool_choice:
            # "none": the tools stay in the prompt — so the fleet's cached
            # tools+rules prefix is READ, not re-written — but the model may
            # only answer in words (the gate's rewrite, 2026-09-26).
            kw["tool_choice"] = {"type": tool_choice}
        # The current request format has exactly one 1h breakpoint when the
        # first system block is marked. Don't attribute writes to it if another
        # 1h system or tool breakpoint is added later.
        rules_breakpoint = (
            isinstance(sys_param, list) and bool(sys_param)
            and sys_param[0].get("cache_control") == _EPHEMERAL_1H
            and sum(b.get("cache_control") == _EPHEMERAL_1H
                    for b in [*sys_param, *tools]) == 1
        )
        has_image = any(_has_image(message.get("content")) for message in msgs)

        async def _create(model: str, fallback: str | None = None):
            from app.services import ai_budget

            resp = None
            try:
                resp = await self._client.messages.create(
                    model=model,
                    max_tokens=self._max_tokens,
                    system=sys_param,
                    messages=msgs,
                    tools=tools,
                    **kw,
                    **_model_params(model),
                )
                return resp
            finally:
                try:
                    usage = _battr(resp, "usage")
                    await ai_budget.record_request(
                        model, self.purpose, _provider_usage(usage) if usage is not None else None,
                        has_image=has_image, fallback=fallback,
                        rules_prefix=(sys_param[0]["text"], tools) if rules_breakpoint else None,
                        rules_dimensions=getattr(system, "rules_dimensions", ()),
                    )
                except Exception:
                    pass  # Preserve the provider result or error if telemetry fails.
        model = self._model
        fb = fallback_model(model)
        try:
            resp = await _create(model)
        except Exception as exc:
            from anthropic import BadRequestError
            if fb is None or not isinstance(exc, BadRequestError):
                raise
            import logging
            logging.getLogger("neema.agent").warning(
                "%s rejected the request (%s) — answered on %s", model, exc, fb)
            model, resp = fb, await _create(fb, fallback="bad_request")
            fb = None
        if fb is not None and getattr(resp, "stop_reason", "") == "refusal":
            import logging
            logging.getLogger("neema.agent").warning(
                "%s declined (%s) — answered on %s", model,
                getattr(getattr(resp, "stop_details", None), "category", None), fb)
            # Meter the declined call too: it was billed.
            await self._meter(model, resp)
            model, resp = fb, await _create(fb, fallback="refusal")
        self.last_model = model
        r = _blocks_to_response(resp.content)
        r.stop_reason = resp.stop_reason or "end_turn"
        u = resp.usage
        # cache_creation_input_tokens lumps 5m and 1h writes together; the
        # nested breakdown (when the SDK provides it) says how much was written
        # at the 1h TTL, which bills 2× rather than 1.25× — cost telemetry
        # needs the split to stay honest.
        cc = getattr(u, "cache_creation", None)
        r.usage = {
            "input_tokens": getattr(u, "input_tokens", 0) or 0,
            "output_tokens": getattr(u, "output_tokens", 0) or 0,
            "cache_read_tokens": getattr(u, "cache_read_input_tokens", 0) or 0,
            "cache_write_tokens": getattr(u, "cache_creation_input_tokens", 0) or 0,
            "cache_write_1h_tokens": (getattr(cc, "ephemeral_1h_input_tokens", 0) or 0) if cc else 0,
        }
        # EVERY call is metered here, by purpose (owner, 2026-09-26): the
        # breaker and /api/health see the whole day, not only the agent's loop
        # — on the model that actually answered.
        try:
            from app.services import ai_budget
            await ai_budget.meter(model, r.usage, self.purpose)
        except Exception:
            pass
        # How long the cached prefixes waited since their last use — whether a
        # longer cache TTL would pay is a question of these gaps (cache_gaps).
        if self._cache:
            try:
                from app.services import cache_gaps
                await cache_gaps.record(self.purpose, system, messages, tools, r.usage)
            except Exception:
                pass
        return r


    async def _meter(self, model: str, resp) -> None:
        u = getattr(resp, "usage", None)
        try:
            from app.services import ai_budget
            await ai_budget.meter(model, {
                "input_tokens": getattr(u, "input_tokens", 0) or 0,
                "output_tokens": getattr(u, "output_tokens", 0) or 0,
                "cache_read_tokens": getattr(u, "cache_read_input_tokens", 0) or 0,
                "cache_write_tokens": getattr(u, "cache_creation_input_tokens", 0) or 0,
            }, self.purpose)
        except Exception:
            pass


class FakeLLM:
    """Replays scripted turns. Each script entry is either:
      - {"text": "..."}                              → final assistant reply
      - {"tools": [{"name":..., "input":{...}}, ...]} → tool calls (one round)
    A counter makes tool_use ids unique across the run.
    """

    def __init__(self, script: list[dict]):
        self._script = list(script)
        self._i = 0
        self._uid = 0

    async def complete(self, *, system: str, messages: list[dict], tools: list[dict],
                       tool_choice: str | None = None) -> LLMResponse:
        if self._i >= len(self._script):
            return LLMResponse(assistant_content=[{"type": "text", "text": ""}], text="")
        step = self._script[self._i]
        self._i += 1
        if "tools" in step:
            blocks, calls = [], []
            for t in step["tools"]:
                self._uid += 1
                tid = f"toolu_{self._uid}"
                blocks.append({"type": "tool_use", "id": tid, "name": t["name"], "input": t.get("input", {})})
                calls.append(ToolCall(id=tid, name=t["name"], input=t.get("input", {})))
            return LLMResponse(assistant_content=blocks, tool_calls=calls, stop_reason="tool_use")
        text = step.get("text", "")
        return LLMResponse(assistant_content=[{"type": "text", "text": text}], text=text)
