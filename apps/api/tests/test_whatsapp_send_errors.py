"""A WhatsApp text send that Meta refuses (2026-12-14).

A staff reply failed with "Couldn't send the reply: Server error '500 Internal
Server Error' for url 'https://graph.facebook.com/…/messages'": Meta's own
answer was thrown away, the failure log had no provider code, and nobody could
tell what Meta said. Meta's 5xx is temporary, so the send is tried once more;
what Meta answered is kept on the error; the colleague reads what happened.
"""
import asyncio
import json

import httpx
import pytest

from app.services import messaging
from app.services.agent_health import classify, safe_failure_details

URL = "https://graph.facebook.com/v26.0/752950797900067/messages"
META_500 = {"error": {"message": "An unknown error has occurred.", "type": "OAuthException",
                      "code": 1, "error_subcode": 99, "fbtrace_id": "AbC"}}
META_131047 = {"error": {"message": "Re-engagement message", "type": "OAuthException", "code": 131047,
                         "error_data": {"details": "More than 24 hours have passed since the recipient last replied."}}}
SENT = {"messaging_product": "whatsapp", "messages": [{"id": "wamid.OK"}]}


def _resp(status: int, body: dict) -> httpx.Response:
    return httpx.Response(status, json=body, request=httpx.Request("POST", URL))


@pytest.fixture
def graph(monkeypatch):
    answers: list[httpx.Response] = []
    posts: list[dict] = []

    async def post(url, body):
        posts.append(body)
        return answers.pop(0)

    monkeypatch.setattr(messaging, "_post_graph", post)
    monkeypatch.setattr(messaging, "_RETRY_5XX_AFTER_S", 0)
    return answers, posts


def test_a_meta_500_is_tried_once_more_and_the_reply_goes_out(graph):
    answers, posts = graph
    answers += [_resp(500, META_500), _resp(200, SENT)]
    assert asyncio.run(messaging._send_waba("254700000001", "Thank you")) == "wamid.OK"
    assert len(posts) == 2 and posts[0] == posts[1]          # the same message, sent once more


def test_a_second_500_fails_with_what_meta_said(graph):
    answers, posts = graph
    answers += [_resp(500, META_500), _resp(500, META_500)]
    with pytest.raises(messaging.WhatsAppSendError) as got:
        asyncio.run(messaging._send_waba("254700000001", "Thank you"))
    exc = got.value
    assert len(posts) == 2                                   # never more than one retry
    assert isinstance(exc, httpx.HTTPStatusError)            # old callers still catch it
    assert exc.code == 1 and "An unknown error" in exc.meta_message
    assert "graph.facebook.com" not in exc.for_staff()
    assert exc.for_staff() == ("WhatsApp had a problem on its side and the message did not go out "
                               "(Meta error 1). Please try again in a minute.")
    # Meta's passing trouble, not a dead token (no "regenerate the WABA token"
    # alarm), and the failure log keeps Meta's code
    assert classify(exc) == "other"
    assert safe_failure_details({"kind": "other", "error": str(exc), "provider_code": exc.provider_code})["provider_code"] == 1


def test_a_rejected_token_is_filed_as_whatsapp(graph):
    answers, _ = graph
    answers += [_resp(401, {"error": {"message": "Error validating access token", "type": "OAuthException", "code": 190}})]
    with pytest.raises(messaging.WhatsAppSendError) as got:
        asyncio.run(messaging._send_waba("254700000001", "Hi"))
    assert classify(got.value) == "whatsapp"
    assert classify(got.value) in __import__("app.services.agent_health", fromlist=["ACTIONABLE"]).ACTIONABLE


def test_the_failure_record_carries_the_code(graph):
    from app.services.agent_health import read_turn_failures, record_turn_failure

    class Redis:
        def __init__(self): self.kv = {}
        async def incr(self, k):
            self.kv[k] = int(self.kv.get(k, 0)) + 1
            return self.kv[k]
        async def expire(self, k, t): return True
        async def set(self, k, v, ex=None):
            self.kv[k] = v
            return True
        async def get(self, k): return self.kv.get(k)

    answers, _ = graph
    answers += [_resp(500, META_500), _resp(500, META_500)]
    with pytest.raises(messaging.WhatsAppSendError) as got:
        asyncio.run(messaging._send_waba("254700000001", "Hi"))
    r = Redis()
    asyncio.run(record_turn_failure(r, "254700000001", got.value))
    rec = asyncio.run(read_turn_failures(r))
    assert rec["kind"] == "other" and rec["provider_code"] == 1


def test_a_refusal_is_not_retried_and_keeps_its_code(graph):
    answers, posts = graph
    answers += [_resp(400, META_131047)]
    with pytest.raises(messaging.WhatsAppSendError) as got:
        asyncio.run(messaging._send_waba("254700000001", "Hello again"))
    assert len(posts) == 1
    # Meta's code is in the error's text, for any caller that looks for it
    assert "131047" in str(got.value)
    assert got.value.for_staff() == "Re-engagement message (Meta error 131047)."


def test_an_answer_without_json_still_fails_cleanly(graph):
    answers, _ = graph
    bad = httpx.Response(502, text="<html>Bad Gateway</html>", request=httpx.Request("POST", URL))
    answers += [bad, bad]
    with pytest.raises(messaging.WhatsAppSendError) as got:
        asyncio.run(messaging._send_waba("254700000001", "Hi"))
    assert got.value.code is None
    assert got.value.for_staff().startswith("WhatsApp had a problem on its side")
    assert json.dumps(got.value.for_staff())                 # plain text, no markup
