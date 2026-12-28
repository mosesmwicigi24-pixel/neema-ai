"""Deterministic contact evidence must not invent a country or an owner."""
from datetime import datetime, timezone

from app.services import reported_contact as contact


def test_national_phone_uses_country_and_explicit_ownership():
    assert contact.extract("My phone is 0712345678", channel="messenger", region="KE") == {
        "phone": "+254712345678"
    }
    assert contact.extract("0712345678", channel="messenger", region="KE") == {}
    assert contact.extract("0712345678", channel="messenger", region="KE", phone_requested=True) == {
        "phone": "+254712345678"
    }
    assert contact.extract("0712345678", channel="messenger", phone_requested=True) == {}
    assert contact.extract("My phone is 0712345678", channel="messenger", region="ZA") == {
        "phone": "+27712345678"
    }


def test_phone_ambiguity_and_message_provenance():
    for message in (
        "M-Pesa receipt 0712345678", "My phone is +254712345678 or 0722345678",
        "Call the driver on 0712345678", "My phone is 0712345678 or 0722345678",
        "https://wa.me/0712345678",
    ):
        assert contact.extract(message, channel="messenger", region="KE", phone_requested=True) == {}
    assert contact.extract("0712345678", channel="messenger", region="KE",
                           phone_requested=True, meta={"forwarded": True}) == {}
    assert contact.extract("0712345678", channel="facebook", region="KE", phone_requested=True) == {}


def test_local_country_requires_strong_evidence_at_time_of_message():
    state = {"geo": {"probable_country": {"value": "KE", "by": "stated", "confidence": "high",
                                          "at": "2026-12-28T06:00:00+00:00"}}}
    assert contact.country_evidence(state) == "KE"
    earlier = datetime(2026, 12, 28, 5, tzinfo=timezone.utc)
    assert contact.country_evidence(state, at=earlier) is None
    state["geo"]["probable_country"]["confidence"] = "possible"
    assert contact.country_evidence(state) is None
    state["geo"]["probable_country"]["confidence"] = "high"
    state["geo"]["probable_country"]["by"] = "ip"
    assert contact.country_evidence(state) is None
