"""Staff payment evidence without a separate AI review.

Recognize explicit customer statements and reuse existing translated messages
and grounded observations from an ordinary Neema turn. Hub remains the sole
authority for payment approval and settlement.
"""
from __future__ import annotations

import hashlib
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, case, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import JSONB, array
from sqlalchemy.orm import aliased

from app.models.agent_activity import AgentActivity

from app.models.conversation import Conversation
from app.models.message import Message

log = logging.getLogger(__name__)

EVIDENCE_KEY = "staff_payment_report"
VERSION = 1
# Midnight on 24 December in Nairobi (UTC+3).
REVIEW_START = datetime(2026, 12, 24, tzinfo=timezone(timedelta(hours=3))).astimezone(timezone.utc)

# This staff queue requires a completed-payment statement. The agent's
# broader "paid_claim" signal also covers receipts and questions.
_CLAIM = re.compile(
    r"(?:^|[.!\n,;:]\s*|^(?:hi|hello|yes|done|ok(?:ay)?|good morning|thank you)\s+)"
    r"(?:(?:i|we)(?:'ve| have)? (?:already |just |now )?(?:paid|(?:sent|transferred|remitted) (?:the |my |our )?"
    r"(?:payment|deposit|balance|money|cash|amount|full amount|(?:kes|ksh|usd) ?\d+)|"
    r"(?:made|completed) (?:the |a |my |our )?(?:payment|deposit|bank transfer)|"
    r"settled (?:the |my |our )?(?:bill|invoice|balance|payment))|"
    r"(?:just |already )?paid(?=\s*(?:$|[.!,]|by\b|via\b|for\b|through\b|in\b|"
    r"with\b|the\b|kes\b|ksh\b|usd\b|\d))|"
    r"(?:my |our )?payment (?:is |has been )?(?:done|made|sent|completed|went through)|"
    r"(?:nime|tume)(?:sha)?(?:lipa|tuma (?:pesa|hela|malipo|doh|dooh)|fanya malipo))\b"
)

# A completed transfer can be stated without the verb "payer", especially in
# French. Require a first-person completed action and a payment-related object.
_FR_PAYMENT_OBJECT = (
    r"(?:(?:le|la|un|une|mon|ma|notre|les|mes|nos) |l')?"
    r"(?:paiement|argent|virement|transfert (?:d'argent|bancaire)|versement|acompte|solde)"
)
_FR_CLAIM = re.compile(
    r"(?:^|[.!\n,;:]\s*)(?:(?:bonjour|bonsoir|oui|merci|hi|hello|yes|done|ok(?:ay)?|good morning|thank you)\s+)?"
    r"(?:(?:j'ai|nous avons) (?:d[ée]j[àa] |bien |juste )?(?:pay[ée]|"
    rf"(?:effectu[ée]|fait|r[ée]alis[ée]|envoy[ée]|transf[ée]r[ée]|vers[ée]|r[ée]gl[ée]) {_FR_PAYMENT_OBJECT})|"
    r"(?:je viens|nous venons) (?:de payer|(?:d'(?:effectuer|envoyer)|de (?:faire|r[ée]aliser|transf[ée]rer|verser|r[ée]gler)) "
    rf"{_FR_PAYMENT_OBJECT})|paiement effectu[ée])\b"
)

_ES_CLAIM = re.compile(
    r"(?:^|[.!\n,;:]\s*)(?:(?:hola|buenos d[ií]as|s[ií]|gracias)\s+)?"
    r"(?:(?:yo |nosotros )?(?:ya )?(?:pagu[ée]|he pagado|hemos pagado|acabo de pagar|"
    r"(?:hice|realic[ée]|efectu[ée]|acabo de realizar) (?:el |un )?pago|"
    r"(?:envi[ée]|transfer[íi]) (?:el |mi )?(?:dinero|pago|dep[óo]sito))|pago (?:realizado|efectuado))\b"
)
_PT_CLAIM = re.compile(
    r"(?:^|[.!\n,;:]\s*)(?:(?:ol[áa]|sim|obrigad[oa])\s+)?"
    r"(?:(?:eu |n[óo]s )?(?:j[áa] )?(?:paguei|pagamos|acabei de pagar|"
    r"(?:fiz|efetuei|realizei|acabei de fazer) (?:o |um )?pagamento|"
    r"(?:enviei|transferi) (?:o |meu )?(?:dinheiro|pagamento|dep[óo]sito))|"
    r"pagamento (?:efetuado|realizado|feito))\b"
)
_ID_CLAIM = re.compile(
    r"(?:^|[.!\n,;:]\s*)(?:(?:halo|selamat pagi|ya|terima kasih)\s+)?"
    r"(?:(?:saya|kami|aku|kita) (?:sudah|telah|dah) (?:membayar|bayar|"
    r"melakukan pembayaran|(?:mengirim|transfer|mentransfer) (?:uang|pembayaran))|"
    r"(?:sudah|telah|dah) (?:saya |kami )?(?:bayar|membayar)|"
    r"pembayaran (?:sudah|telah) (?:dilakukan|selesai))\b"
)
_TL_CLAIM = re.compile(
    r"(?:^|[.!\n,;:]\s*)(?:(?:hello|opo|salamat)\s+)?"
    r"(?:(?:nakapagbayad|nagbayad|nakabayad) na (?:po )?(?:ako|kami|tayo)|"
    r"bayad na(?: po)?(?=\s*(?:$|[.!?,]))|"
    r"(?:naipadala|na-send) (?:ko|namin) na (?:po )?ang (?:bayad|pera))\b"
)
_RO_CLAIM = re.compile(
    r"(?:^|[.!\n,;:]\s*)(?:(?:bun[ăa]|da|mulțumesc)\s+)?"
    r"(?:(?:am (?:pl[ăa]tit|efectuat plata|trimis banii)|plata a fost efectuat[ăa]))\b"
)
_HA_CLAIM = re.compile(r"(?:^|[.!\n,;:]\s*)na (?:riga na )?biya ku[ɗd]in?\b")
_TN_CLAIM = re.compile(r"(?:^|[.!\n,;:]\s*)ke (?:setse ke )?duetse\b")
_SN_CLAIM = re.compile(r"(?:^|[.!\n,;:]\s*)(?:nda|ta)(?:to)?bhadhara\b")
_TW_CLAIM = re.compile(
    r"(?:^|[.!\n,;:]\s*)matua (?:(?:me )?(?:nneɛma|adeɛ|ade|sika)[^.!?\n]{0,30}\bka|sika no)\b"
)

# The SQL prefilter is deliberately broader than the direct rules. New
# semantic reports bypass it altogether; no language depends on these words.
LEGACY_TERMS = ("paid|payment|sent|transferred|lipa|tuma|pay[ée]|paiement|pagu|pagado|"
                "argent|virement|transfert|versement|acompte|solde")
DIRECT_TERMS = (
    "paid|payment|sent|transferred|money|lipa|tuma|malipo|settled|deposit|remitted|invoice|"
    "pay[ée]|paiement|argent|virement|transfert|versement|acompte|solde|payer|"
    "pag|dinero|dinheiro|dep[óo]sito|transfer|bayar|bayad|"
    "pl[ăa]tit|plata|banii|biya|duetse|bhadhara|matua|"
    "bezahlt|pagato|оплатил|оплатила|оплатив|оплатила|thanh toán|"
    "भुगतान|ادائیگی|دفعت|دفعنا|支払|支付|付款|결제|지불|mtcn|moneygram|"
    "don pay|payment kar diya|kofuta|bixiya|kwishyura|kuriha|okusasula|asechulo|"
    "ndalipira|lefile|khokhele|hlawulele|san ow[oóò]|deja peye|nakabayad|"
    "betalt|betaald|betaal|ödemesini|zapłacił|maksanut|שילמתי"
)

_TRANSFER_REFERENCE = re.compile(
    r"^(?:my )?(?:mtcn(?: (?:number|is))?\s*[:#-]?\s*(?:\d[ -]?){9}\d|"
    r"moneygram (?:reference|ref)(?: (?:number|is))?\s*[:#-]?\s*(?:\d[ -]?){7}\d)(?=\s*(?:$|[.!]))"
)

_LOCAL_CLAIMS = (
    (_FR_CLAIM, r"\b(?:si|pas|jamais|aucun(?:e)?|exemple|[ée]chou[ée]|annul[ée]|rembours[ée])\b"),
    (_ES_CLAIM, r"\b(?:si|no|nunca|ejemplo|fall[óo]|cancelad[oa]|rechazad[oa]|reembolsad[oa])\b"),
    (_PT_CLAIM, r"\b(?:se|n[ãa]o|nunca|exemplo|falhou|cancelad[oa]|recusad[oa]|reembolsad[oa])\b"),
    (_ID_CLAIM, r"\b(?:belum|tidak|gagal|dibatalkan|jika|kalau)\b"),
    (_TL_CLAIM, r"\b(?:hindi|di pa|wala pa|kung|nabigo|kinansela)\b"),
    (_RO_CLAIM, r"\b(?:nu|n-am|dac[ăa]|eșuat|anulat|respins)\b"),
    (_HA_CLAIM, r"\b(?:idan|ban|ba a|kuskure|an soke)\b"),
    (_TN_CLAIM, r"\b(?:fa|ga ke|ga se|paletswe)\b"),
    (_SN_CLAIM, r"\b(?:kana|handina|hatina|zvakundikana)\b"),
    (_TW_CLAIM, r"\b(?:sɛ|mentua)\b"),
    # High-confidence completed-payment expressions in regional languages.
    (re.compile(r"^(?:i|we) don pay\b"), r"\b(?:never|no|if|fail|refund)\b"),
    (re.compile(r"^maine [^.!?]{0,60}payment kar diya hai\b"), r"\b(?:nahi|nahin|agar|failed|refund)\b"),
    (re.compile(r"^nasili kofuta mbongo\b"), r"\b(?:te|soki|ezongi)\b"),
    (re.compile(r"^waxaan hore u bixiya(?:y|ye) lacag(?:ta)?\b"), r"\b(?:ma|haddii|la joojiyay)\b"),
    (re.compile(r"^namaze kwishyura\b"), r"\b(?:ntabwo|sinishyuye|niba)\b"),
    (re.compile(r"^maze kuriha\b"), r"\b(?:sinariha|ntariha|niba)\b"),
    (re.compile(r"^namaze okusasula ssente\b"), r"\b(?:sisasudde|sinasasula|bwe)\b"),
    (re.compile(r"^asechulo oda\b"), r"\b(?:ok|ka)\b"),
    (re.compile(r"^ndalipira [^.!?]{0,60}\bkale\b"), r"\b(?:sindinalipire|ngati)\b"),
    (re.compile(r"^ke se ke lefile\b"), r"\b(?:ha ke|haeba)\b"),
    (re.compile(r"^sengiyikhokhele\b"), r"\b(?:angikakhokhi|uma)\b"),
    (re.compile(r"^sengiyihlawulele\b"), r"\b(?:andikahlawuli|ukuba)\b"),
    (re.compile(r"^mo ti san ow[oóò]\b"), r"\b(?:k[oò]|b[ií])\b"),
    (re.compile(r"^mwen deja peye\b"), r"\b(?:pa|si|anile)\b"),
    (re.compile(r"^nakabayad na (?:ko|mi)\b"), r"\b(?:wala|dili|kung|napakyas)\b"),
    (re.compile(r"^jeg har (?:allerede )?betalt\b"), r"\b(?:ikke|hvis|annulleret)\b"),
    (re.compile(r"^ik heb [^.!?]{0,100}\bbetaald\b"), r"\b(?:niet|geen|als|mislukt|geannuleerd)\b"),
    (re.compile(r"^ek het [^.!?]{0,100}\bbetaal\b"), r"\b(?:nie|geen|as|misluk)\b"),
    (re.compile(r"^sipari[şs]imin ödemesini yaptım\b"), r"\b(?:yapmadım|eğer|iptal|başarısız)\b"),
    (re.compile(r"^(?:już )?zapłacił(?:em|am)\b"), r"\b(?:nie|jeśli|anulowano)\b"),
    (re.compile(r"^olen (?:jo )?maksanut\b"), r"\b(?:en|jos|peruutettu)\b"),
    (re.compile(r"^(?:כבר )?שילמתי\b"), r"לא שילמתי|אם |בוטל|נכשל"),
    (re.compile(r"^(?:ich habe|wir haben) [^.!?]{0,100}\bbezahlt\b"),
     r"\b(?:nicht|kein|keine|wenn|fehlgeschlagen|storniert|zurückgebucht)\b"),
    (re.compile(r"^(?:io )?(?:ho|abbiamo) (?:già )?pagato\b"),
     r"\b(?:non|se|annullato|rimborsato|fallito)\b"),
    (re.compile(r"^я (?:(?:уже|вже) )?(?:оплатил[а]?|оплатив)\b"),
     r"\b(?:не|если|отмен[а-я]+|возврат[а-я]*)\b"),
    (re.compile(r"^(?:tôi|chúng tôi|em) đã thanh toán\b"),
     r"\b(?:chưa|không|nếu|thất bại|hoàn tiền|hủy)\b"),
    (re.compile(r"^(?:मैंने|हमने) [^।?!]{0,100}भुगतान कर दिया है"),
     r"नहीं|अगर|यदि|असफल|रद्द|वापस"),
    (re.compile(r"^(?:میں نے|ہم نے) [^۔?!]{0,100}ادائیگی کر دی ہے"),
     r"نہیں|اگر|ناکام|منسوخ|واپس"),
    (re.compile(r"^(?:لقد )?(?:دفعت|دفعنا) (?:ثمن|المبلغ|مبلغ|الدفعة|قيمة)"),
     r"لم أدفع|لم ندفع|إذا|لو |فشل|ألغ|استرد"),
    (re.compile(r"^(?:我|我们)(?:已(?:经)?|刚刚)(?:支付|付款)(?:了|完毕|完成|成功)?"),
     r"没有|未成功|失败|取消|退款|如果|是否|吗"),
    (re.compile(r"^(?:注文の代金は|代金は|支払いは)(?:すでに|既に)?支払いました"),
     r"まだ|ません|失敗|取消|返金|もし|か[。？]?$"),
    (re.compile(r"^(?:(?:주문 대금을 |주문 결제를 |결제를 |대금을 )(?:이미 )?(?:지불했습니다|결제했습니다|완료했습니다)|(?:이미 )?(?:지불했습니다|결제했습니다))"),
     r"아직|않았|실패|취소|환불|만약|습니까"),
)


def contradicted_payment(text):
    normalized = re.sub(r"[^\S\n]+", " ", text.strip().lower().replace("’", "'"))
    # A later sentence can reverse an apparently positive first clause.
    if re.search(r"\b(?:failed|reversed|refunded|cancelled|canceled|[ée]chou[ée]|annul[ée]|rembours[ée]|"
                 r"fall[óo]|cancelad[oa]|rechazad[oa]|reembolsad[oa]|falhou|recusad[oa]|gagal|"
                 r"dibatalkan|nabigo|kinansela|eșuat|anulat|respins)\b|"
                 r"失败|退款|返金|支払い失敗|환불|결제 실패|फेल|असफल|ناکام|فشل التحويل", normalized):
        return True
    if re.search(r"\b(?:haven't|hasn't|didn't|did not|have not|never) (?:paid|pay)\b|"
                 r"\b(?:another|other) (?:supplier|shop|store|business)\b|\belsewhere\b", normalized):
        return True
    return False


def explicit_payment_claim(text):
    if not isinstance(text, str) or contradicted_payment(text):
        return False
    normalized = re.sub(r"[^\S\n]+", " ", text.strip().lower().replace("’", "'"))
    for clause in re.split(r"(?<=[.!?。।！？؟\n])\s*|,\s*(?=(?:can|could|will|would) you (?:please )?(?:confirm|check|verify)|¿)", normalized):
        if (any(mark in clause for mark in ("?", "？", "؟")) or re.search(r"\b(?:if|unless|not|never|nothing|haven't|hasn't|failed|reversed|"
                                       r"refunded|example|hypothetically|sijalipa|pas encore)\b", clause)):
            continue
        if _CLAIM.search(clause) or _TRANSFER_REFERENCE.search(clause):
            return True
        if any(pattern.search(clause) and not re.search(negation, clause)
               for pattern, negation in _LOCAL_CLAIMS):
            return True
    return False


_LEGACY_CLAIM = re.compile(
    r"(?:^|[.!\n,;:]\s*|^(?:hi|hello|yes|done|ok(?:ay)?|good morning|thank you)\s+)"
    r"(?:(?:i|we)(?:'ve| have)? (?:already |just |now )?(?:paid|(?:sent|transferred) (?:the |my |our )?"
    r"(?:payment|deposit|balance|money|cash|full amount|(?:kes|ksh|usd) ?\d+))|"
    r"(?:just |already )?paid(?=\s*(?:$|[.!,]|by\b|via\b|for\b|through\b|in\b|"
    r"with\b|the\b|kes\b|ksh\b|usd\b|\d))|"
    r"(?:my |our )?payment (?:is |has been )?(?:done|made|sent|completed|went through)|"
    r"(?:nime|tume)(?:sha)?(?:lipa|tuma (?:pesa|hela|malipo))|"
    r"(?:j[áa] )?paguei|ya pagu[ée]|he pagado)\b"
)

def legacy_payment_claim(text):
    if not isinstance(text, str):
        return False
    normalized = re.sub(r"[^\S\n]+", " ", text.strip().lower().replace("’", "'"))
    for clause in re.split(r"(?<=[.!?\n])\s*", normalized):
        if ("?" in clause or re.search(r"\b(?:if|unless|not|never|nothing|haven't|hasn't|failed|reversed|"
                                       r"refunded|example|hypothetically|sijalipa|pas encore)\b", clause)):
            continue
        if _LEGACY_CLAIM.search(clause):
            return True
        if _FR_CLAIM.search(clause) and not re.search(
            r"\b(?:si|pas|jamais|aucun(?:e)?|exemple|[ée]chou[ée]|annul[ée]|rembours[ée])\b",
            clause,
        ):
            return True
    return False


def message_source():
    """User-written text/captions and completed voice-note transcripts only.

    Image descriptions, attachment names and OCR are never payment reports.
    """
    m = Message
    return case(
        (or_(m.media_type.is_(None), m.media_type.in_(("", "text")),
             and_(m.created_at >= REVIEW_START, m.media_type == "audio",
                  m.transcript_status == "done")), m.text),
        else_=m.media_caption,
    )


def eligible_source(source):
    m, c = Message, Conversation
    return (
        m.sender == "user", m.direction == "inbound",
        m.media_type.is_distinct_from("note"),
        or_(m.person_id.is_(None), m.person_id == c.person_id),
        source.is_not(None), func.length(func.trim(source)) > 0,
        # These events contain generated display text, not the words of the sender.
        func.coalesce(m.raw_meta["kind"].astext, "").not_in(
            ("reaction", "call_permission", "call", "call_notice", "system", "deleted",
             "sticker", "unsupported", "welcome", "location", "contacts", "story_mention",
             "edited", "form", "order", "album")
        ),
    )


def source_fingerprint(source: str) -> str:
    # A change detector, never used as a security credential.
    return hashlib.md5(source.encode("utf-8"), usedforsecurity=False).hexdigest()


def valid_evidence(source):
    marker = Message.raw_meta[EVIDENCE_KEY]
    return and_(marker["version"].astext == str(VERSION),
                marker["source_md5"].astext == func.md5(source))


def candidate_filter(source, note_report=None):
    marker = Message.raw_meta[EVIDENCE_KEY]
    translation = saved_translation(source)
    return or_(
        and_(Message.created_at < REVIEW_START, source.op("~*")(LEGACY_TERMS)),
        and_(Message.created_at >= REVIEW_START,
             or_(source.op("~*")(DIRECT_TERMS), translation.op("~*")(DIRECT_TERMS),
                 note_report if note_report is not None else False)),
        and_(valid_evidence(source), marker["status"].astext == "report"),
    )


def semantic_quote(marker, source: str) -> str | None:
    """Read only a current, grounded positive classification of this message."""
    if not isinstance(marker, dict) or marker.get("version") != VERSION or marker.get("status") != "report":
        return None
    if marker.get("source_md5") != source_fingerprint(source):
        return None
    quote = marker.get("quote")
    return quote if isinstance(quote, str) and quote.strip() and len(quote) <= 500 and quote in source else None



def saved_translation(source):
    """Only cached translations of the current customer's actual words.

    Captions and generated image descriptions are separate sources. The existing
    translation path clears cached text on edits. Avoid interpreting truncated
    long-message translations as complete payment evidence.
    """
    m = Message
    return case(
        (and_(source == m.text, func.length(source) <= 500,
              or_(m.media_type.is_(None), m.media_type.in_(("", "text")),
                  and_(m.media_type == "audio", m.transcript_status == "done")),
              m.translated_text.is_not(None), m.translated_text != source,
              func.coalesce(m.raw_meta["kind"].astext, "") != "edited"),
         m.translated_text),
        else_=None,
    )


def historical_note_report():
    """Reuse a previously paid-for explicit model state reading only when a
    single inbound message and Neema reply can be associated with that event.

    The old activity rows have no message ID. Ambiguous multi-message turns,
    floor-only readings and a later customer message cannot be attributed.
    """
    m, c = aliased(Message), aliased(Conversation)
    activity = aliased(AgentActivity)
    other = aliased(Message)
    reply = aliased(Message)
    window_start = activity.created_at - timedelta(minutes=5)
    other_inbound = select(other.id).where(
        other.conversation_id == m.conversation_id, other.id != m.id,
        other.direction == "inbound", other.sender == "user",
        other.created_at >= window_start, other.created_at <= activity.created_at,
    ).correlate(m, activity).exists()
    answered = select(reply.id).where(
        reply.conversation_id == m.conversation_id,
        reply.direction == "outbound", reply.sender == "ai",
        reply.created_at > m.created_at, reply.created_at <= activity.created_at,
        reply.created_at >= activity.created_at - timedelta(seconds=45),
    ).correlate(m, activity).exists()
    # The activity trail JSON-encodes each argument value at write time.
    candidates = select(m.id).select_from(activity).join(
        c, activity.conversation_id == c.id
    ).join(m, m.conversation_id == c.id).where(
        m.sender == "user", m.direction == "inbound",
        or_(m.person_id.is_(None), m.person_id == c.person_id),
        activity.conversation_id == c.id,
        activity.person_id.is_not_distinct_from(c.person_id),
        activity.tool == "customer_state",
        activity.payload["args"]["said"].astext == '"paid_claim"',
        activity.payload["args"]["source"].astext == '"note"',
        activity.created_at >= REVIEW_START, m.created_at >= REVIEW_START,
        m.created_at >= window_start, m.created_at <= activity.created_at,
        answered, ~other_inbound,
    )
    return Message.id.in_(candidates)


def report_quote(source, at, marker=None, translation=None, note_report=False):
    """Return the original customer's words, never a translated quote."""
    if at < REVIEW_START:
        return semantic_quote(marker, source) or (source[:500] if legacy_payment_claim(source[:500]) else None)
    if explicit_payment_claim(source) and explicit_payment_claim(source[:500]):
        return source[:500]
    grounded = semantic_quote(marker, source)
    if grounded and isinstance(marker, dict) and marker.get("origin") == "staff":
        return grounded
    if contradicted_payment(source) or re.search(
        r"^\s*(?:i|we) (?:will|(?:am|are) going to|plan to) (?:pay|send|transfer)\b",
        source.casefold()
    ):
        return None
    if grounded:
        return grounded
    if translation:
        return source[:500] if explicit_payment_claim(translation) else None
    trivial = {"hi", "hello", "thanks", "thank you", "ok", "okay", "amen",
               "asante", "merci", "bonjour", "hola", "gracias", "obrigado", "obrigada"}
    if (note_report and len(source) <= 500 and any(ch.isalpha() for ch in source)
            and source.casefold().strip(" .!🙏") not in trivial and not re.search(
        r"[?？؟]|\b(?:if|unless|will pay|not paid|haven't paid|failed|reversed|refunded|"
        r"cancelled|canceled|tomorrow|nitalipa|sijalipa|pas encore)\b", source.casefold()
    )):
        return source
    return None


def parse_quotes(value):
    """A live model may quote multiple incoming messages in the same turn."""
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(q for q in value[:10]
                              if isinstance(q, str) and q.strip() and len(q) <= 500))


async def record_turn_reports(db, *, channel, contact, inbound_ids, quotes, origin):
    """Record only uniquely matched, current inbound messages from this turn.

    Quotes from older chat history or another person's thread cannot enter the
    queue. Atomic JSONB updates preserve concurrent receipt links and edits.
    No new model call and no payment-state writes.
    """
    quotes = parse_quotes(quotes)
    ids = []
    for value in inbound_ids or ():
        try:
            ids.append(uuid.UUID(str(value)))
        except (ValueError, TypeError):
            continue
    if not ids or not quotes:
        return 0
    m, c = Message, Conversation
    source = message_source()
    rows = (await db.execute(
        select(m.id, source, c.id, c.person_id).join(c, m.conversation_id == c.id)
        .where(*eligible_source(source), m.id.in_(ids), m.created_at >= REVIEW_START,
               c.channel == channel, or_(c.external_id == contact, c.wa_id == contact))
    )).all()
    saved = 0
    for quote in quotes:
        matches = [(mid, body, cid, pid) for mid, body, cid, pid in rows if quote in body]
        if len(matches) != 1:
            continue
        mid, body, cid, pid = matches[0]
        # A tiny word common to both positive and negative statements is not evidence.
        normalized_quote = quote.casefold().strip(" .!?,")
        if (len(normalized_quote) < 3 or not any(ch.isalpha() for ch in quote)
                or normalized_quote in {"payment", "money", "receipt", "amount", "reference", "sent",
                                        "order", "malipo", "paiement", "argent"}
                or contradicted_payment(body)):
            continue
        # Save the whole source fingerprint; the marker is invalid after an edit.
        saved += await _store_report(db, mid, body, cid, pid, quote, origin)
    return saved


async def capture_turn_reports(*, channel, contact, inbound_ids, quotes, origin):
    """Separate best-effort evidence transaction; never interfere with a reply."""
    if not inbound_ids or not parse_quotes(quotes):
        return
    from app.database import AsyncSessionLocal
    try:
        async with AsyncSessionLocal() as db:
            await record_turn_reports(db, channel=channel, contact=contact,
                                      inbound_ids=inbound_ids, quotes=quotes, origin=origin)
            await db.commit()
    except Exception as exc:
        log.warning("Could not persist payment report from %s: %s", origin, type(exc).__name__)


def make_marker(body, quote, origin, *, agent_id=None):
    marker = {"version": VERSION, "source_md5": source_fingerprint(body),
              "status": "report", "quote": quote, "origin": origin,
              "at": datetime.now(timezone.utc).isoformat()}
    if agent_id is not None:
        marker["agent_id"] = str(agent_id)
    return marker


async def _store_report(db, mid, body, cid, pid, quote, origin, *, agent_id=None):
    marker = make_marker(body, quote, origin, agent_id=agent_id)
    source = message_source()
    current = Message.raw_meta[EVIDENCE_KEY]
    result = await db.execute(
        update(Message)
        .where(Message.id == mid, Message.conversation_id == cid,
               Conversation.id == cid, Conversation.person_id.is_not_distinct_from(pid),
               *eligible_source(source), func.md5(source) == source_fingerprint(body),
               ~func.coalesce(and_(valid_evidence(source), current["status"].astext == "report"), False))
        .values(raw_meta=func.jsonb_set(
            case((func.jsonb_typeof(Message.raw_meta) == "object", Message.raw_meta),
                 else_=literal({}, type_=JSONB)),
            array([EVIDENCE_KEY]), literal(marker, type_=JSONB), True))
    )
    return result.rowcount


def original_words(message):
    if message.media_type in (None, "", "text") or (
        message.media_type == "audio" and message.transcript_status == "done"
        and message.created_at >= REVIEW_START
    ):
        return message.text
    return message.media_caption


def staff_marked(message) -> bool:
    meta = getattr(message, "raw_meta", None)
    marker = meta.get(EVIDENCE_KEY) if isinstance(meta, dict) else None
    if not isinstance(marker, dict) or marker.get("origin") != "staff":
        return False
    source = original_words(message)
    return bool(source and semantic_quote(marker, source))


async def staff_report(db, message_id, agent_id, *, marked):
    """An authorized staff member identifies or removes a missed report.

    Undo is limited to a staff marker without an order/receipt link.
    Return None for an ineligible or now-linked message.
    """
    m, c = Message, Conversation
    source = message_source()
    row = (await db.execute(select(m.id, source, c.id, c.person_id,
                                  m.raw_meta[EVIDENCE_KEY], m.raw_meta["staff_payment_link"])
                           .join(c, m.conversation_id == c.id)
                           .where(m.id == message_id, *eligible_source(source))
                           .with_for_update(of=m))).one_or_none()
    if row is None:
        return None
    mid, body, cid, pid, marker, link = row
    if marked:
        inserted = await _store_report(db, mid, body, cid, pid, body[:500], "staff", agent_id=agent_id)
        is_staff = bool(inserted or (isinstance(marker, dict) and marker.get("origin") == "staff"
                                    and semantic_quote(marker, body)))
        await db.commit()
        return is_staff
    if link is not None:
        await db.rollback()
        return None
    if isinstance(marker, dict) and marker.get("origin") == "staff":
        await db.execute(update(m).where(m.id == mid,
                                         m.raw_meta[EVIDENCE_KEY]["origin"].astext == "staff",
                                         m.raw_meta["staff_payment_link"].astext.is_(None))
                         .values(raw_meta=m.raw_meta.op("-")(EVIDENCE_KEY)))
    await db.commit()
    return False
