"""The read-only "why did the last reply or send fail" route (2 Dec 2026)."""
import asyncio
import json
import types

from app.routers import ops_read


class _Redis:
    def __init__(self, data):
        self.data = data

    async def get(self, k):
        return self.data.get(k)


def _req(redis):
    return types.SimpleNamespace(app=types.SimpleNamespace(state=types.SimpleNamespace(redis=redis)))


def test_nothing_failed_reads_as_zero():
    assert asyncio.run(ops_read.failures(_req(_Redis({})), None)) == {"failed_last_hour": 0}


def test_the_reason_is_given_with_numbers_and_the_contact_masked():
    redis = _Redis({
        "agent:fail:count": "2",
        "agent:fail:last": json.dumps({
            "kind": "other", "wa_id": "254712345678", "at": "2026-12-02T09:20:00+00:00",
            "error": "Meta send to user@example.test +254 700 123 456 refused: (#10) outside the allowed window, "
                     "token ABCdef and https://example.test/download?signature=secret"}),
    })
    got = asyncio.run(ops_read.failures(_req(redis), None))
    assert got["failed_last_hour"] == 2 and got["kind"] == "other" and got["needs_a_human"] is False
    assert got["at"] == "2026-12-02T09:20:00+00:00"
    assert got["contact"].endswith("5678") and "2547" not in got["contact"]
    assert got["provider_code"] == 10 and got["reason"] == "message_window"
    assert got["error"] == "The recipient is outside the allowed messaging window."
    assert not any(fragment in json.dumps(got) for fragment in ("example.test", "700 123", "ABCdef", "signature="))
