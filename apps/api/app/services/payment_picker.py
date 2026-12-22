"""Claim-scoped Hub order lookup for the staff payment desk."""
import asyncio
import hashlib
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from uuid import UUID

import httpx
from sqlalchemy import and_, func, select

from app.core.hub_client import _api_headers, settings
from app.core.phone import is_plausible_phone, same_number, to_e164
from app.models.conversation import Conversation
from app.models.person import Identifier, Identity
from app.services.purchase_history import OK, _ask, phone_key, verified_phones

SEARCH_LIMIT = 20
ORDER_CODES = re.compile(r"[A-Z0-9][A-Z0-9 /._-]{1,63}", re.ASCII)
EXACT_ORDER_CODE = re.compile(r"[A-Z0-9][A-Z0-9._/-]{1,49}", re.ASCII)
_ORDER_IN_TEXT = re.compile(
    r"(?<![\w/-])(?:POS|WA|ONL|WEB|ORD|BH)-[A-Z0-9]+(?:[-/][A-Z0-9]+)*(?![\w/-])"
    r"|\border\s+(?:(?:number|no\.?|ref(?:erence)?)\s*[:#]?\s*|#\s*|)"
    r"([A-Z][A-Z0-9]*-[A-Z0-9]+(?:[-/][A-Z0-9]+)*|[0-9]{3,})(?![\w/-]|[,.]\d)",
    re.IGNORECASE,
)
_REPLY_QUOTE = re.compile(r'\[replying to your message: "[^\n]*?"\]\s*', re.IGNORECASE)
PAYMENT_REFERENCES = ("payment_number", "provider_transaction_id", "provider_reference")
def valid_receipt(value):
    return 1 <= len(value) <= 255 and all(ch.isprintable() for ch in value)
DEAD = {"cancelled", "canceled", "void", "voided", "refunded", "failed"}


class LookupUnavailable(Exception):
    pass


class LookupForbidden(Exception):
    """Hub integration credential lacks lookup access."""
    pass


class LookupBlocked(Exception):
    def __init__(self, state: str):
        self.state = state
        super().__init__(state)


def reference_key(value):
    return value.strip().upper() if isinstance(value, str) else ""


def order_reference_key(value):
    reference = reference_key(value)
    filename = re.fullmatch(r"RECEIPT-([A-Z0-9][A-Z0-9._/-]{1,49})\.PDF", reference, re.ASCII)
    return filename[1] if filename else reference


def order_references(*texts):
    """Keep order numbers from the customer's words, outside quoted messages."""
    return {
        code for text in texts if isinstance(text, str)
        for hit in _ORDER_IN_TEXT.finditer(_REPLY_QUOTE.sub("", text))
        if EXACT_ORDER_CODE.fullmatch(code := reference_key(hit.group(1) or hit.group()))
    }


def order_id(value):
    return value if type(value) is int and 0 < value <= 2**53 - 1 else None


async def claim_phones(db, claims):
    if not claims:
        return {}
    people = {UUID(claim["conversation_id"]): claim["person"] for claim in claims}
    c, i = Conversation, Identifier
    rows = await db.execute(
        select(c.id, c.person_id, c.channel, c.wa_id, i.value)
        .outerjoin(i, and_(i.person_id == c.person_id, i.type == "phone", func.lower(i.confidence) == "deterministic"))
        .where(c.id.in_(people))
    )
    candidates = {}
    direct = {}
    for cid, person, channel, handle, identifier in rows:
        if str(person or cid) != people[cid]:
            continue
        if channel == "whatsapp" and is_plausible_phone(handle):
            direct[str(cid)] = to_e164(handle, proven=True)
        elif is_plausible_phone(identifier) and (number := to_e164(identifier)):
            candidates.setdefault(str(cid), set()).add(number)
    unambiguous = {cid: next(iter(numbers)) for cid, numbers in candidates.items() if len(numbers) == 1}
    return {**unambiguous, **direct}


async def claim_phone(db, claim):
    return (await claim_phones(db, [claim])).get(claim["conversation_id"])


async def verified_thread_phone(db, channel, handle):
    if channel == "whatsapp" and is_plausible_phone(handle):
        return to_e164(handle, proven=True)
    person = await db.scalar(select(Identity.person_id).where(
        Identity.channel == channel, Identity.external_id == handle,
        Identity.confidence == "deterministic",
    ))
    if person is None:
        return None
    verified, _ = await verified_phones(db, channel=channel, handle=handle, person_id=person)
    phones = {number for raw in verified if (number := to_e164(raw))}
    return next(iter(phones)) if len(phones) == 1 else None


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()


async def hub_get(client, path, **params):
    try:
        response = await client.get(
            f"{settings.hub_api_url.rstrip('/')}/api/v1/admin/orders{path}",
            headers=_api_headers(), params=params,
        )
        response.raise_for_status()
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise LookupUnavailable from exc
    if not isinstance(body, dict):
        raise LookupUnavailable
    return body


async def order_detail(client, oid, number):
    order = (await hub_get(client, f"/{oid}", include_receipt_documents=1)).get("order")
    if not isinstance(order, dict) or order_id(order.get("id")) != oid or order.get("order_number") != number:
        raise LookupUnavailable
    return order


def receipt_documents(order):
    documents = {}
    rows = order.get("receipt_documents", [])
    if not isinstance(rows, list):
        raise LookupUnavailable
    for receipt in rows:
        if (isinstance(receipt, dict) and receipt.get("status") == "issued"
                and (pid := order_id(receipt.get("payment_id")))
                and (number := reference_key(receipt.get("number")))):
            documents.setdefault(pid, set()).add(number)
    return documents


def payment_codes(payment, documents):
    codes = {code for field in PAYMENT_REFERENCES if (code := reference_key(payment.get(field)))}
    return codes | documents.get(payment.get("id"), set())


def receipt_matches(order, receipt):
    payments = order.get("payments")
    if not isinstance(payments, list):
        raise LookupUnavailable
    documents = receipt_documents(order)
    return [
        payment for payment in payments
        if isinstance(payment, dict) and order_id(payment.get("id"))
        and order_id(payment.get("order_id")) == order_id(order.get("id"))
        and receipt in payment_codes(payment, documents)
    ]


def usable_payment(payment):
    try:
        return (payment.get("status") in {"paid", "pending"} and not payment.get("voided_at")
                and not payment.get("removed_at") and payment.get("approval_status") != "rejected"
                and not payment.get("refunded_at") and Decimal(str(payment.get("refund_amount") or 0)) == 0)
    except InvalidOperation:
        return False


def payment_status_fields(payment):
    fields = {}
    state = payment.get("status")
    if state in {"pending", "paid", "failed", "void", "voided", "refunded", "cancelled", "canceled"}:
        fields["status"] = state
    if payment.get("refunded_at"):
        fields["status"] = "refunded"
    elif payment.get("voided_at"):
        fields["status"] = "voided"
    approval = payment.get("approval_status")
    if approval in {"approved", "pending_review", "rejected", "not_required"}:
        fields["approval"] = approval
    return fields


def viable_order(row):
    return not ({row.get("status"), row.get("payment_status")} & DEAD)


def invoice_number(row):
    document = row.get("invoice_document")
    return row.get("invoice_number") or (document.get("number") if isinstance(document, dict) else None)


def summary(row):
    number = row["order_number"]
    channel = row.get("sales_bucket") or row.get("channel")
    order_type = row.get("order_type")
    if row.get("source_channel") == "whatsapp" or order_type == "whatsapp" or number.startswith("WA-"):
        source = "whatsapp"
    elif channel == "web" or order_type == "online":
        source = "web"
    elif channel in {"chat", "till"} or order_type == "pos":
        source = "chat_till"
    else:
        source = "invoice" if invoice_number(row) else "other"
    currency = str(row.get("currency_code") or "")
    total = row.get("total_amount")
    return {"id": row["id"], "number": number, "source": source, "invoice": invoice_number(row),
            "at": row.get("created_at"), "currency": currency if re.fullmatch("[A-Z]{3}", currency) else None,
            "amount": str(total) if type(total) in (str, int, float)
            and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", str(total)) else None,
            "status": row.get("payment_status"), "selectable": viable_order(row), "match": "phone"}


def _valid_row(row):
    return (isinstance(row, dict) and order_id(row.get("id"))
            and isinstance(row.get("order_number"), str) and bool(row["order_number"].strip()))


def _owns(row, phone, recent, customer_id):
    uid = row.get("customer_id")
    if order_id(uid) and customer_id and uid != customer_id:
        return False
    return (row["id"] in recent and recent[row["id"]]["order_number"] == row["order_number"]
            or bool(customer_id and uid == customer_id)
            or same_number(phone, row.get("customer_phone"), proven=True)
            or (isinstance(row.get("user"), dict) and same_number(phone, row["user"].get("phone"), proven=True)))


async def _search(client, term):
    result = await hub_get(client, "", search=term, per_page=SEARCH_LIMIT)
    rows = result.get("data")
    if (not isinstance(rows, list) or not all(map(_valid_row, rows))
            or type(result.get("last_page")) is not int):
        raise LookupUnavailable
    return rows, result["last_page"] > 1


async def _details(client, rows):
    return await asyncio.gather(*(order_detail(client, row["id"], row["order_number"]) for row in rows),
                                return_exceptions=True)


async def _phone_history(phone, client=None, *, allow_masked_echo=False):
    if client is None:
        status, body, _ = await _ask(phone)
        if status != OK:
            raise LookupUnavailable
    else:
        body = await hub_get(client, "/by-phone", phone=phone)
    if not body:
        raise LookupUnavailable
    echo = body.get("phone")
    # Hub masks the echo for this scoped read. Compare the expected rendering of
    # the exact requested number; never use masked row phones to identify a buyer.
    canonical = phone_key(phone, proven=True)
    masked = allow_masked_echo and canonical and echo == f"+{canonical[0]}••••{canonical[-4:]}"
    if not masked and not same_number(phone, echo, proven=True):
        raise LookupUnavailable
    customers, history = body.get("customers"), body.get("orders")
    if (not isinstance(customers, list) or not all(isinstance(row, dict) and order_id(row.get("id")) for row in customers)
            or not isinstance(history, list) or not all(map(_valid_row, history))):
        raise LookupUnavailable
    if len(customers) > 1:
        return None, {}, False, True
    customer_id = customers[0]["id"] if customers else None
    recent = {row["id"]: row for row in history
              if not customer_id or row.get("customer_id") in (None, customer_id)}
    return customer_id, recent, bool(body.get("orders_truncated")), False


async def exact_order(client, phone, reference, *, allow_masked_echo=False):
    """Read one exact order through the verified, scoped Hub phone history."""
    reference = order_reference_key(reference)
    if not phone or not EXACT_ORDER_CODE.fullmatch(reference):
        return None
    if not settings.hub_api_url or not settings.hub_api_token:
        raise LookupUnavailable
    customer_id, recent, truncated, shared = await _phone_history(phone, client, allow_masked_echo=allow_masked_echo)
    if shared:
        return None
    matches = [o for o in recent.values() if reference_key(o["order_number"]) == reference]
    if not matches and truncated:
        hits, limited = await _search(client, reference)
        if limited:
            raise LookupUnavailable
        matches = [o for o in hits if reference_key(o["order_number"]) == reference
                   and _owns(o, phone, recent, customer_id)]
    if len(matches) != 1:
        return None
    candidate = matches[0]
    detail = await order_detail(client, candidate["id"], candidate["order_number"])
    if not _owns(detail, phone, recent, customer_id):
        return None
    # The buyer on an order can differ from a linked Hub profile. Do not use a
    # contradictory whole phone to validate an automatic payment check.
    buyer = detail.get("customer_phone")
    if is_plausible_phone(buyer) and not same_number(phone, buyer, proven=True):
        return None
    return detail


async def receipt_lookup(client, phone, receipt, expected_order_id=None):
    """Ask Hub to check exact receipt ownership, scope and global collisions."""
    payload = {"phone": phone, "receipt": receipt}
    if expected_order_id is not None:
        payload["expected_order_id"] = expected_order_id
    try:
        response = await client.post(
            f"{settings.hub_api_url.rstrip('/')}/api/v1/admin/orders/receipt-lookup",
            headers=_api_headers(), json=payload,
        )
        if response.status_code in (401, 403):
            raise LookupForbidden
        response.raise_for_status()
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise LookupUnavailable from exc
    states = {"receipt_matched", "receipt_unmatched", "receipt_conflict", "shared_phone", "reference_conflict"}
    if not isinstance(body, dict) or body.get("status") not in states:
        raise LookupUnavailable
    return body


async def _receipt_result(client, phone, reference, receipt, expected_order_id):
    body = await receipt_lookup(client, phone, receipt, expected_order_id)
    state = body["status"]
    if state != "receipt_matched":
        return {"state": state, "orders": [], "truncated": False}
    oid, pid, number = body.get("order_id"), body.get("payment_id"), body.get("order_number")
    if not order_id(oid) or not order_id(pid) or not isinstance(number, str) or not number.strip():
        raise LookupUnavailable
    if expected_order_id is not None and oid != expected_order_id:
        raise LookupUnavailable
    detail = await order_detail(client, oid, number)
    matched = receipt_matches(detail, receipt)
    if len(matched) != 1 or matched[0].get("id") != pid:
        raise LookupUnavailable
    if not viable_order(detail) or not usable_payment(matched[0]):
        return {"state": "receipt_unmatched", "orders": [], "truncated": False}
    if reference and not any(reference == reference_key(value) for value in (number, invoice_number(detail))):
        return {"state": "reference_conflict", "orders": [], "truncated": False}
    candidate = summary(detail)
    candidate.update(selectable=True, match="receipt", hub_transaction=payment_status_fields(matched[0]))
    return {"state": "receipt_matched", "orders": [candidate], "truncated": False, "_payment_id": pid}


async def _lookup(phone, reference, receipt, expected_order_id=None):
    if receipt:
        async with httpx.AsyncClient(timeout=5, limits=httpx.Limits(max_connections=4)) as client:
            return await _receipt_result(client, phone, reference, receipt, expected_order_id)
    customer_id, recent, truncated, shared = await _phone_history(phone, allow_masked_echo=True)
    if shared:
        return {"state": "shared_phone", "orders": [], "truncated": False}
    rows = dict(recent)
    async with httpx.AsyncClient(timeout=5, limits=httpx.Limits(max_connections=4)) as client:
        if reference and not any(
            reference in {reference_key(row["order_number"]), reference_key(invoice_number(row))}
            for row in rows.values()
        ):
            hits, limited = await _search(client, reference)
            truncated |= limited
            older = [hit for hit in hits if hit["id"] not in rows and _owns(hit, phone, recent, customer_id)]
            for detail in await _details(client, older):
                if isinstance(detail, LookupUnavailable):
                    truncated = True
                elif isinstance(detail, BaseException):
                    raise detail
                elif _owns(detail, phone, recent, customer_id):
                    rows[detail["id"]] = detail
    picks = []
    for row in rows.values():
        if reference and not any(reference in reference_key(value)
                                 for value in (row["order_number"], invoice_number(row))):
            continue
        picks.append(summary(row))
    picks.sort(key=lambda row: (row["at"] or "", row["id"]), reverse=True)
    return {"state": "ok", "orders": picks, "truncated": truncated, "_payment_id": None}


async def lookup(phone, reference="", receipt="", *, expected_order_id=None):
    if not phone:
        return {"state": "no_phone", "orders": [], "truncated": False}
    if not settings.hub_api_url or not settings.hub_api_token:
        raise LookupUnavailable
    reference, receipt = order_reference_key(reference), reference_key(receipt)
    if (reference and not ORDER_CODES.fullmatch(reference)) or (receipt and not valid_receipt(receipt)):
        return {"state": "invalid_reference", "orders": [], "truncated": False}
    try:
        async with asyncio.timeout(12):
            return await _lookup(phone, reference, receipt, expected_order_id)
    except TimeoutError as exc:
        raise LookupUnavailable from exc


def _time(value):
    if not isinstance(value, str):
        return None
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None
    return when.timestamp() if when.tzinfo is not None else None


def prioritize_report_orders(result, claim):
    """Prefer exact evidence and show when a phone match postdates the claim."""
    reported = _time(claim.get("at"))
    reference = reference_key(claim.get("reference"))

    def rank(row):
        ordered = _time(row.get("at"))
        row["after_report"] = ordered is not None and reported is not None and ordered > reported
        row["report_reference"] = bool(reference and (
            row["id"] == claim.get("hub_id") and reference_key(row["number"]) == reference
        ))
        return row["match"] == "receipt", row["report_reference"], not row["after_report"], ordered or 0, row["id"]

    result["orders"].sort(key=rank, reverse=True)
