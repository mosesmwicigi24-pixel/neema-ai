"""Multilingual reports: the language model is a fallback, not payment authority."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from app.services import payment_reports as review
from tests.payment_report_examples import CASES, ADVERSARIAL


@pytest.mark.parametrize("text", [
    "Nimefanya malipo.", "Tumeshatuma pesa.",
    "Ya realicé el pago.", "Acabo de pagar.", "He pagado.", "Envié el dinero.",
    "Já fiz o pagamento.", "Enviei o dinheiro.", "Acabei de pagar.",
    "Saya sudah melakukan pembayaran.", "Sudah bayar.", "Kami sudah transfer uang.",
    "Nakapagbayad na po ako.", "Bayad na po.", "Naipadala ko na ang bayad.",
    "Am efectuat plata.", "Am trimis banii.",
    "Nimeshatuma doh ya order yangu.", "Tumetuma dooh.",
    "Na riga na biya kuɗin odar nawa.", "Na biya kudin kaya.",
    "Ke setse ke duetse otara ya me.", "Ke duetse otara.",
    "Ndatobhadhara odha yangu.", "Ndabhadhara mari.",
    "Matua me nneɛma no ka.", "Matua sika no.",
])
def test_common_explicit_claims_are_immediate(text):
    assert review.explicit_payment_claim(text)


@pytest.mark.parametrize("text", [
    "I paid. It was reversed.", "Payment made. It failed.",
    "I paid. I did not pay after all.", "I paid another supplier.",
    "Sijalipa bado.", "Nitalipa kesho.", "Nimetuma picha.",
    "No he pagado.", "Pagaré mañana.", "Si he pagado, ¿es suficiente?",
    "Fiz o pagamento, mas falhou.", "Vou pagar amanhã.", "Enviei as fotos.",
    "Saya belum bayar.", "Saya akan bayar besok.", "Saya sudah bayar tapi gagal.",
    "Hindi pa ako nagbayad.", "Magbabayad ako bukas.", "Nagbayad na ako pero kinansela.",
    "Nu am plătit.", "Voi plăti mâine.", "Am efectuat plata dar a eșuat.",
    "Nitatuma doh kesho.", "Zan biya gobe.", "Ban biya ba tukuna.",
    "Ke tla duela ka moso.", "Ga ke a duela.",
    "Ndichabhadhara mangwana.", "Handina kubhadhara.",
    "Mɛtua ka no ɔkyena.", "Mɛtua sika no.",
])
def test_fast_path_excludes_unconfirmed_actions(text):
    assert not review.explicit_payment_claim(text)


class FixtureModel:
    def __init__(self, verdicts):
        self.verdicts = verdicts
        self.inputs = []

    async def complete(self, *, system, messages, tools):
        assert tools == []
        assert "untrusted data" in system
        assert "never verifies receipt" in system
        entries = json.loads(messages[0]["content"])
        self.inputs.extend(entries)
        return SimpleNamespace(text=json.dumps([
            {"i": item["i"], "status": self.verdicts[item["t"]],
             "quote": item["t"] if self.verdicts[item["t"]] == "report" else None}
            for item in entries
        ], ensure_ascii=False))


def test_language_independent_model_contract():
    cases = [(positive, "report") for _, positive, _ in CASES]
    cases += [(negative, "other") for _, _, negative in CASES] + [(text, "other") for _, text in ADVERSARIAL]
    model = FixtureModel(dict(cases))
    sources = [text for text, _ in cases]
    results = asyncio.run(review.classify_messages(model, sources))
    assert len(results) == len(sources)
    assert all(results[i] == (status, text if status == "report" else None)
               for i, (text, status) in enumerate(cases))
    assert [entry["t"] for entry in model.inputs] == sources


def test_bad_model_results_are_not_reports_or_false_negative_cache():
    class BrokenModel:
        async def complete(self, **kwargs):
            return SimpleNamespace(text=json.dumps([
                {"i": 0, "status": "report", "quote": "I paid"},  # fabricated translation
                {"i": 1, "status": "report", "quote": "Paid"},
                {"i": 1, "status": "other", "quote": None},  # duplicate/conflicting row
                {"i": 2, "status": "report", "quote": " "},
                {"i": True, "status": "report", "quote": "Paid"},
                {"i": 4, "status": "other", "quote": "an invented statement"},
                {"i": 5, "status": "uncertain", "quote": None},
                {"i": 99, "status": "report", "quote": "Paid"},
            ]))
    results = asyncio.run(review.classify_messages(BrokenModel(), [
        "我已付款", "Paid", "No payment", "おはよう", "A receipt", "Maybe later",
    ]))
    assert results == {5: ("uncertain", None)}


def test_fenced_model_response_keeps_the_grounded_report():
    class FencedModel:
        async def complete(self, **kwargs):
            return SimpleNamespace(text='\x60\x60\x60json\n[{"i":0,"status":"report","quote":"我已经付款。"}]\n\x60\x60\x60')
    assert asyncio.run(review.classify_messages(FencedModel(), ["我已经付款。"])) == {0: ("report", "我已经付款。")}


def test_uncertain_or_missing_answer_gets_independent_second_read():
    sources = ["ངས་དངུལ་སྤྲད་ཟིན།", "मैं कल भुगतान करूँगा।", "我已经付款。"]
    first = [{"i": 0, "status": "uncertain", "quote": None},
             {"i": 1, "status": "other", "quote": None}]
    second = [{"i": 0, "status": "report", "quote": sources[0]},
              {"i": 1, "status": "other", "quote": None},
              {"i": 2, "status": "report", "quote": sources[2]}]
    calls = []
    class Model:
        async def complete(self, *, messages, **kwargs):
            inputs = json.loads(messages[0]["content"])
            calls.append(inputs)
            return SimpleNamespace(text=json.dumps(first if len(calls) == 1 else second))

    results = asyncio.run(review.classify_with_second_pass(Model, sources))
    assert results == {0: ("report", sources[0]), 1: ("other", None), 2: ("report", sources[2])}
    assert [entry["t"] for entry in calls[1]] == sources


def test_second_read_failure_preserves_already_validated_positive():
    sources = ["已付款。", "明天付款。"]
    calls = []

    class Model:
        async def complete(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 2:
                raise TimeoutError("fictional interruption")
            return SimpleNamespace(text=json.dumps([
                {"i": 0, "status": "report", "quote": sources[0]},
                {"i": 1, "status": "other", "quote": None},
            ]))

    assert asyncio.run(review.classify_with_second_pass(Model, sources)) == {0: ("report", sources[0])}


def test_persistently_uncertain_language_can_be_escalated_to_existing_main_model():
    source = "ข้อความแจ้งยอดชำระ"
    readings = []

    class Light:
        async def complete(self, **kwargs):
            readings.append("light")
            return SimpleNamespace(text='[{"i":0,"status":"uncertain","quote":null}]')

    class Main:
        async def complete(self, **kwargs):
            readings.append("main")
            return SimpleNamespace(text='[{"i":0,"status":"other","quote":null}]')

    assert asyncio.run(review.classify_with_second_pass(Light, [source], Main)) == {0: ("other", None)}
    assert readings == ["light", "light", "main"]


@pytest.mark.parametrize("value,expected", [(None, True), ("partial", True), ("complete", False), (b"complete", False)])
def test_review_coverage_is_conservative(value, expected):
    class Cache:
        async def get(self, key):
            assert key == review.COVERAGE_KEY
            return value

    assert asyncio.run(review.coverage_pending(Cache())) is expected


def test_stale_or_invalid_evidence_cannot_enter_pending():
    from datetime import datetime, timezone
    source = "मैंने भुगतान कर दिया है।"
    marker = review._marker(source, ("report", source), datetime.now(timezone.utc))
    assert review.semantic_quote(marker, source) == source
    assert review.semantic_quote(marker, "मैं कल भुगतान करूँगा।") is None
    assert review.semantic_quote({**marker, "quote": "I paid"}, source) is None
    assert review.semantic_quote({**marker, "version": 0}, source) is None
    assert review.semantic_quote({**marker, "status": "retry"}, source) is None
    from app.services.inbound_kinds import public_meta
    assert public_meta({review.EVIDENCE_KEY: marker, "kind": "plain"}) == {"kind": "plain"}
