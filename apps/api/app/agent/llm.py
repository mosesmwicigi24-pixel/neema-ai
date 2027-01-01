"""LLM client abstraction for the Tier 2 agent.

Per the repo guardrails, external services sit behind an interface with a fake so
the suite runs with no network/secrets. `AnthropicLLM` is the real Claude client;
`FakeLLM` replays a scripted sequence of turns so tests can drive a full
sell→confirm→order flow deterministically.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from app.core.ai_pricing import estimate_cost_usd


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
    # Token counts and the per-request cost total in millionths of a dollar.
    usage: dict = field(default_factory=dict)


class LLM(Protocol):
    async def complete(
        self, *, system: str | list[str], messages: list[dict], tools: list[dict]
    ) -> LLMResponse: ...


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
    # THREE blocks = [shared rules | this market and channel | this customer]
    # (runtime.run_turn, 2026-12-06). The middle one is the same for every
    # customer of a market on a channel and holds the channel's rules (about
    # 5,000 tokens on comments): it gets a long-lived breakpoint of its own, so
    # a new conversation reads it instead of writing it into its own prefix.
    # With the two the conversation can carry (`_cache_last_message`) that is
    # four breakpoints, the most a request may hold. Two blocks keep the old
    # shape: the second is one customer's, and is not marked.
    if len(blocks) >= 3:
        blocks[1] = {**blocks[1], "cache_control": _EPHEMERAL_1H}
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
        # Cache breakpoints can mark a later tool result, but the API prohibits
        # them directly on a signed thinking block.
        if (isinstance(new_content[-1], dict)
                and new_content[-1].get("type") not in ("thinking", "redacted_thinking")):
            new_content[-1] = {**new_content[-1], "cache_control": _EPHEMERAL}
        # A turn's notes are its last block: mark the customer's words before
        # them too, so the NEXT turn — where this message returns without its
        # notes — reads the whole conversation instead of re-writing it.
        if (len(new_content) > 1 and _is_turn_note(new_content[-1])
                and isinstance(new_content[-2], dict)
                and new_content[-2].get("type") not in ("thinking", "redacted_thinking")):
            new_content[-2] = {**new_content[-2], "cache_control": _EPHEMERAL}
        last["content"] = new_content
    out[-1] = last
    return out


def _image_blocks(messages: list[dict]) -> int:
    """How many pictures a request carries (each is re-sent, and billed as
    input, on every call of a chat that holds photos)."""
    n = 0
    for m in messages or []:
        c = m.get("content") if isinstance(m, dict) else None
        if not isinstance(c, list):
            continue
        for b in c:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "image":
                n += 1
            elif b.get("type") == "tool_result" and isinstance(b.get("content"), list):
                n += sum(1 for x in b["content"] if isinstance(x, dict) and x.get("type") == "image")
    return n


async def _count(event: str, purpose: str, n: int = 1) -> None:
    try:
        from app.services import ai_budget
        await ai_budget.count(event, purpose, n)
    except Exception:
        pass                     # the count must never cost a reply


def _model_params(model: str) -> dict:
    """What each model is asked for beyond the common request. The 5.5 models
    think adaptively by default; their effort is set explicitly: the main
    model keeps `high` (its own default — the same care as today's replies),
    the light model `low` (greetings, thanks, the reviewer's line: it skips
    thinking on simple asks). Older models take nothing extra — Haiku 4.5
    rejects `effort`."""
    m = (model or "").lower()
    if m.startswith("claude-sonnet-5-6"):
        from app.core.config import settings
        return {"output_config": {"effort": settings.tier2_sonnet_56_effort}}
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


def _response_usage(resp) -> dict:
    u = getattr(resp, "usage", None)
    cc = getattr(u, "cache_creation", None)
    return {
        "input_tokens": getattr(u, "input_tokens", 0) or 0,
        "output_tokens": getattr(u, "output_tokens", 0) or 0,
        "cache_read_tokens": getattr(u, "cache_read_input_tokens", 0) or 0,
        "cache_write_tokens": getattr(u, "cache_creation_input_tokens", 0) or 0,
        "cache_write_1h_tokens": (getattr(cc, "ephemeral_1h_input_tokens", 0) or 0) if cc else 0,
    }


def _cost_microusd(model: str, usage: dict) -> int:
    prompt_tokens = usage["input_tokens"] + usage["cache_read_tokens"] + usage["cache_write_tokens"]
    usd = estimate_cost_usd(
        model, prompt_tokens, usage["output_tokens"],
        cached_tokens=usage["cache_read_tokens"],
        cache_write_tokens=usage["cache_write_tokens"],
        cache_write_1h_tokens=usage["cache_write_1h_tokens"],
    )
    return round(usd * 1_000_000)


def _incomplete_trial_response(model: str, response) -> bool:
    """Retry a 5.6 candidate on the configured fallback before any tool acts.

    Context exhaustion can leave partial text; max_tokens can be consumed
    entirely by thinking. Leave tool-bearing responses and ordinary truncated
    text to the existing turn-level safeguards instead of retrying blindly.
    """
    stop = getattr(response, "stop_reason", "")
    if not model.lower().startswith("claude-sonnet-5-6") or stop not in (
        "max_tokens", "model_context_window_exceeded"
    ):
        return False
    parsed = _blocks_to_response(response.content)
    return not parsed.tool_calls and (stop == "model_context_window_exceeded" or not parsed.text)


class AnthropicLLM:
    """Real Claude client (async), with prompt caching + usage capture."""

    # A caller may mark a block of its own message for the cache (the
    # reviewer's check list and market facts); a test double takes plain text.
    accepts_cache_blocks = True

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
        async def _create(model: str):
            from app.agent.usage_attribution import record_request
            record_request(model, self.purpose, sys_param, msgs, tools)
            return await self._client.messages.create(
                model=model,
                max_tokens=self._max_tokens,
                system=sys_param,
                messages=msgs,
                tools=tools,
                **kw,
                **_model_params(model),
            )
        model = self._model
        fb = fallback_model(model)
        previous_usage = None
        previous_cost = 0
        try:
            resp = await _create(model)
        except Exception as exc:
            from anthropic import BadRequestError
            if fb is None or not isinstance(exc, BadRequestError):
                raise
            import logging
            logging.getLogger("neema.agent").warning(
                "%s rejected the request (%s) — answered on %s", model, exc, fb)
            model, resp = fb, await _create(fb)
            fb = None
            await _count("fallback", self.purpose)
        if fb is not None and (getattr(resp, "stop_reason", "") == "refusal"
                               or _incomplete_trial_response(model, resp)):
            import logging
            logging.getLogger("neema.agent").warning(
                "%s did not complete the request (%s) — answered on %s", model,
                getattr(getattr(resp, "stop_details", None), "category", None)
                or getattr(resp, "stop_reason", ""), fb)
            # Meter the declined call too: it was billed.
            previous_usage = _response_usage(resp)
            previous_cost = _cost_microusd(model, previous_usage)
            await self._meter(model, resp)
            model, resp = fb, await _create(fb)
            await _count("fallback", self.purpose)
        self.last_model = model
        photos = _image_blocks(msgs)
        if photos:
            await _count("photo_calls", self.purpose)
            await _count("photos_sent", self.purpose, photos)
        r = _blocks_to_response(resp.content)
        r.stop_reason = resp.stop_reason or "end_turn"
        r.usage = _response_usage(resp)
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
        # Keep the per-request price as an integer so turn-level aggregation
        # cannot accidentally move several short Haiku calls to the expensive
        # long-context tier (or price a paid fallback as the answering model).
        final_cost = _cost_microusd(model, r.usage)
        combined_usage = dict(r.usage)
        if previous_usage is not None:
            for name, value in previous_usage.items():
                combined_usage[name] += value
        combined_usage["estimated_cost_microusd"] = previous_cost + final_cost
        r.usage = combined_usage
        return r


    async def _meter(self, model: str, resp) -> None:
        try:
            from app.services import ai_budget
            await ai_budget.meter(model, _response_usage(resp), self.purpose)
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
