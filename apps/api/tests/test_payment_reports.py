"""Direct rules and evidence reuse without model calls."""
from datetime import datetime, timedelta, timezone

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
    "MTCN: 1234567890", "MoneyGram reference number: 12345678",
    "I have paid, can you confirm?", "I made the payment.", "We have settled the invoice.",
    "I've completed the bank transfer.", "I transferred the amount.",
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
    "What is the MTCN?", "MTCN: 123456789", "Reference: 12345678",
    "If I have paid, can you confirm?", "我已经付款。退款了。",
    "I will settle the invoice.", "I made the payment but it failed.", "I haven't made the payment.",
])
def test_fast_path_excludes_unconfirmed_actions(text):
    assert not review.explicit_payment_claim(text)



@pytest.mark.parametrize("language,positive,negative", [
    case for case in CASES if case[0] in {
        "Arabic", "Hindi", "German", "Italian", "Vietnamese", "Russian", "Ukrainian",
        "Urdu", "Chinese", "Japanese", "Korean", "Haitian Creole", "Lingala",
        "Somali", "Luganda", "Kinyarwanda", "Kirundi", "Nigerian Pidgin", "Hinglish",
        "Dholuo (Luo)", "Chichewa", "Sesotho", "Zulu", "Xhosa", "Yoruba", "Cebuano",
        "Danish", "Dutch", "Afrikaans", "Turkish", "Polish", "Finnish", "Hebrew",
    }
])
def test_new_direct_language_rules(language, positive, negative):
    assert review.explicit_payment_claim(positive), language
    assert not review.explicit_payment_claim(negative), language


@pytest.mark.parametrize("language,positive,negative", CASES)
def test_existing_translation_and_live_evidence_for_languages(language, positive, negative):
    at = review.REVIEW_START
    # The stored translation belongs to the actual source, and no new model is called.
    assert review.report_quote(positive, at, translation="I have paid for my order.") == positive
    assert not review.explicit_payment_claim(negative), language
    assert review.report_quote(negative, at, translation="I will pay tomorrow.") is None
    marker = {"version": review.VERSION, "status": "report",
              "source_md5": review.source_fingerprint(positive), "quote": positive}
    assert review.report_quote(positive, at, marker=marker) == positive
    assert review.semantic_quote(marker, negative) is None


def test_fresh_review_starts_at_nairobi_midnight_and_keeps_old_direct_reports():
    start = review.REVIEW_START
    assert start == datetime(2026, 12, 23, 21, tzinfo=timezone.utc)
    before = start - timedelta(seconds=1)
    assert review.report_quote("I have paid.", before) == "I have paid."
    assert review.report_quote("我已经付款。", before, translation="I paid.") is None
    assert review.report_quote("我已经付款。", start, translation="I paid.") == "我已经付款。"


def test_invalid_or_edited_marker_cannot_enter_pending():
    source = "मैंने भुगतान कर दिया है।"
    marker = {"version": review.VERSION, "status": "report",
              "source_md5": review.source_fingerprint(source), "quote": source}
    assert review.semantic_quote(marker, source) == source
    assert review.semantic_quote(marker, "मैं कल भुगतान करूँगा।") is None
    assert review.semantic_quote({**marker, "quote": "I paid"}, source) is None
    assert review.semantic_quote({**marker, "version": 0}, source) is None
    from app.services.inbound_kinds import public_meta
    assert public_meta({review.EVIDENCE_KEY: marker, "kind": "plain"}) == {"kind": "plain"}


def test_quote_validation():
    assert review.parse_quotes("我已经付款。") == []
    assert review.parse_quotes(["", None, "I have paid.", "I have paid.", "x" * 501]) == ["I have paid."]
    assert review.report_quote("I will pay tomorrow.", review.REVIEW_START, note_report=True) is None

@pytest.mark.parametrize("name,text", ADVERSARIAL)
def test_adversarial_message_is_not_a_direct_payment_report(name, text):
    assert not review.explicit_payment_claim(text), name
