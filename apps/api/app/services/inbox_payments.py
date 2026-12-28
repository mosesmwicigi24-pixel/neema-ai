"""Staff-only evidence for the two inbox views. Never mutates orders or deals."""
import asyncio
import json
import logging
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

import httpx
from sqlalchemy import String, and_, cast, func, or_, select, tuple_
from sqlalchemy.orm import aliased

from app.core.hub_client import _api_headers, settings
from app.models.checkout_attempt import CheckoutAttempt
from app.models.conversation import Conversation
from app.models.deal import Deal
from app.models.hub_event import HubEventRecord
from app.models.message import Message
from app.models.order_event import OrderEvent
from app.services import payment_picker as picker
from app.services import payment_reports as reports
from app.services.payment_reports import explicit_payment_claim  # noqa: F401 (existing callers)

log = logging.getLogger(__name__)
BATCH = 8
PAID_HINTS = ("paid", "settled", "completed")
_SCAN = "inbox:discovery:v1"
_REQUESTED = _SCAN + ":requested"
_EXACT_CURSOR = "inbox:exact-order:v1:cursor"


def approval(order, oid, number):
    """Only positive evidence from the matching Hub detail can enter Paid."""
    if not isinstance(order, dict) or str(order.get("id")) != str(oid) or not number or order.get("order_number") != number:
        raise ValueError("Unmatched Hub order")
    if order.get("payment_status") != "paid" or order.get("status") in {"cancelled", "canceled", "void", "voided", "refunded"}:
        return None
    return _confirmed_credit(order, oid, partial=False)


def _settled_at(payment, oid):
    """Hub's settled-payment rule, with explicit evidence for a staff queue.

    A manual approval needs its approver and timestamp. The Hub may also
    settle a payment immediately where requires_approval is explicitly false.
    For those records paid_at is the evidence timestamp, not an absent approver.
    """
    if (str(payment.get("order_id")) != str(oid) or payment.get("status") != "paid"
            or payment.get("voided_at") or payment.get("removed_at")
            or payment.get("refunded_at") or Decimal(str(payment.get("refund_amount") or 0)) != 0):
        return None
    approval_status = payment.get("approval_status")
    if approval_status == "approved" and payment.get("approved_by"):
        stamp = payment.get("approved_at")
    elif payment.get("requires_approval") is False and approval_status in (None, "not_required"):
        stamp = payment.get("paid_at")
    else:
        return None
    if not isinstance(stamp, str) or not stamp:
        return None
    at = datetime.fromisoformat(stamp)
    if at.tzinfo is None:
        raise ValueError("Unzoned settlement timestamp")
    return at


def _confirmed_credit(order, oid, *, partial):
    if not isinstance(order.get("payments"), list):
        raise ValueError("Missing Hub evidence")
    settled = [p for p in order["payments"] if p.get("status") == "paid" and not p.get("voided_at")]
    if not settled:
        return None
    times = []
    credited = Decimal(0)
    for p in settled:
        at = _settled_at(p, oid)
        if at is None:
            return None
        # Hub computes counted_amount in the order currency after any FX change.
        credit = Decimal(str(p.get("counted_amount")))
        if not credit.is_finite() or credit <= 0:
            return None
        credited += credit
        times.append(at)
    total = Decimal(str(order.get("total_amount")))
    currency = order.get("currency_code")
    if not total.is_finite() or total <= 0 or not re.fullmatch("[A-Z]{3}", currency or ""):
        raise ValueError("Missing Hub amount")
    if partial:
        if credited >= total:
            return None
        return {"review_state": "partial", "confirmed_at": max(times).isoformat(),
                "currency": currency, "amount": str(total), "balance": str(total - credited)}
    if credited < total:
        return None
    return {"at": max(times).isoformat(), "currency": currency, "amount": str(total)}


def _desk_fields(order):
    """Display only, after approval. No raw payment references or customer data."""
    settled = [p for p in order["payments"] if p.get("status") == "paid" and not p.get("voided_at")]
    methods = {"inmpaybill": "I&M Paybill", "mpesa": "M-Pesa", "m-pesa": "M-Pesa",
               "mpesa_manual": "M-Pesa (Send Money)",
               "cash": "Cash", "paystack": "Paystack", "flutterwave": "Flutterwave",
               "bank_transfer": "Bank transfer", "card": "Card"}
    labels = [methods.get(str(p.get("payment_method") or "").strip().lower()) for p in settled]
    extra = {}
    credited = sum(Decimal(str(p["counted_amount"])) for p in settled)
    if credited != Decimal(str(order["total_amount"])):
        extra["confirmed_amount"] = str(credited)
    if any(labels):
        extra["methods"] = list(dict.fromkeys(v or "Other" for v in labels))
    extra.update(_order_fields(order))
    return extra


def _order_fields(order):
    extra = {}
    items = order.get("items")
    if isinstance(items, list):
        products = []
        for item in items:
            if not isinstance(item, dict):
                continue
            name, variant, qty = item.get("product_name"), item.get("variant_name"), item.get("quantity")
            if isinstance(name, str) and name.strip() and type(qty) is int and qty > 0:
                suffix = f" · {variant.strip()[:48]}" if isinstance(variant, str) and variant.strip() else ""
                products.append(f"{qty} × {name.strip()[:96]}{suffix}")
        if products:
            extra["products"] = products[:20]
            if len(products) > 20:
                extra["products"].append(f"+{len(products) - 20} more")
    state = str(order.get("status") or "").lower()
    states = {"delivered": "Delivered", "completed": "Completed", "dispatched": "Dispatched",
              "shipped": "Shipped", "processing": "Processing", "pending": "Pending",
              "ready": "Ready", "in_production": "In production", "confirmed": "Confirmed"}
    fulfillment = str(order.get("fulfillment_status") or "").lower()
    if state not in {"completed", "delivered"} and fulfillment in {"delivered", "shipped", "dispatched"}:
        state = fulfillment
    if order.get("dispatched_at") and state not in {"delivered", "completed", "shipped"}:
        state = "dispatched"
    if state in states:
        extra["fulfillment"] = states[state]
    return extra


def _has_live_payment_rows(order, oid):
    # An initiated gateway payment with no proof or approval request is not
    # evidence that a customer's money arrived.
    return any(isinstance(payment, dict) and picker.order_id(payment.get("order_id")) == oid
               and picker.usable_payment(payment)
               and (payment.get("status") == "paid"
                    or (payment.get("requires_approval") is True
                        and payment.get("approval_status") == "pending_review"))
               for payment in order.get("payments") or [])


def _review_detail(order, oid, number):
    # approval validates BOTH identifiers before any state, even a cancellation.
    result = approval(order, oid, number)
    if order.get("payment_status") == "refunded" or order.get("status") == "refunded":
        return {"review_state": "refunded"}
    if {order.get("status"), order.get("payment_status")} & {"cancelled", "canceled", "void", "voided"}:
        return {"review_state": "cancelled"}
    if order.get("payment_status") in {"partial", "partially_paid", "deposit"}:
        result = _confirmed_credit(order, oid, partial=True)
    if result:
        result.update(_desk_fields(order))
        if result.get("review_state") == "partial":
            result["hub_payment_pending"] = True
    else:
        state = order.get("payment_status")
        # An exact Hub order explicitly labelled paid, partial or waiting for
        # approval needs clearing whenever strict settlement evidence is absent.
        # Keep that work visible without implying any amount has been confirmed.
        requires_review = state in {"pending_approval", "partial", "partially_paid", "deposit", "paid"}
        requires_review |= state in {"pending", "unpaid"} and _has_live_payment_rows(order, oid)
        if state in {"pending", "unpaid"} or requires_review:
            result = {"review_state": "awaiting", **_order_fields(order)}
            if requires_review:
                result["hub_payment_pending"] = True
            currency, amount = order.get("currency_code"), order.get("total_amount")
            if amount is not None and re.fullmatch("[A-Z]{3}", currency or ""):
                total = Decimal(str(amount))
                if total.is_finite() and total > 0:
                    result.update(currency=currency, amount=str(total))
    return result


def _checked_review_detail(order, oid, number):
    evidence = _review_detail(order, oid, number)
    if evidence:
        evidence["hub_checked_at"] = datetime.now(timezone.utc).isoformat()
    return evidence


async def invalidate_order(redis, order):
    """An event asks for fresh evidence. It cannot grant approval."""
    if redis is None or not order:
        return
    try:
        if not order.hub_order_id or not order.hub_order_number:
            return
        suffix = f"{order.hub_order_id}:{order.hub_order_number}"
        await redis.delete("inbox:approval:v1:" + suffix)
        await redis.delete("inbox:review:v2:" + suffix)
        await redis.delete(_SCAN + ":order:" + suffix)
        await redis.delete("inbox:receipt-review:v2:" + suffix)
    except Exception:
        log.warning("Inbox payment cache invalidation failed; refresh on expiry")


async def _verify(client, redis, oid, number, verify):
    key = f"inbox:approval:v1:{oid}:{number}"
    review_key = f"inbox:review:v2:{oid}:{number}"
    if redis is not None and not verify:
        try:
            hit = await redis.get(key) or await redis.get(review_key)
            if hit:
                cached = json.loads(hit)
                # A prior approval can become invalid after a reversal or refund.
                # Never emit a Paid row without a fresh authoritative Hub read.
                if cached and not cached.get("review_state"):
                    return None, True
                return cached, False
        except Exception:
            log.warning("Inbox approval cache unavailable")
    if not verify:
        return None, True
    try:
        url = f"{settings.hub_api_url.rstrip('/')}/api/v1/admin/orders/{oid}"
        resp = await client.get(url, headers=_api_headers())
        resp.raise_for_status()
        order = resp.json()["order"]
        result = _checked_review_detail(order, oid, number)
    except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError, InvalidOperation):
        log.warning("Hub approval evidence unavailable")
        return None, True
    # A previous API build treats any non-empty v1 entry as full approval.
    # Keep non-final information out of that cache, including during rollback.
    if redis is not None:
        try:
            target = review_key if result and result.get("review_state") else key
            await redis.set(target, json.dumps(result), ex=60)
        except Exception:
            log.warning("Could not cache inbox approval")
    return result, False


async def _verify_picker(client, redis, oid, number, saved, verify):
    key = f"inbox:receipt-review:v2:{oid}:{number}"
    cached = None
    if redis is not None:
        try:
            raw = await redis.get(key)
            cached = json.loads(raw) if raw else None
        except Exception:
            log.warning("Inbox receipt evidence cache unavailable")
    # A staff save supersedes any Hub evidence read before the new link.
    if verify:
        # A payment may have been reversed after cached evidence was written.
        cached = None
    if cached is None:
        if not verify:
            return None, False
        try:
            checked_at = datetime.now(timezone.utc).isoformat()
            order = await picker.order_detail(client, oid, number)
            evidence = _checked_review_detail(order, oid, number)
            codes = {}
            approved = set()
            transactions = {}
            documents = picker.receipt_documents(order)
            for payment in order.get("payments") or []:
                pid = picker.order_id(payment.get("id"))
                if not pid or picker.order_id(payment.get("order_id")) != oid:
                    continue
                transactions[str(pid)] = picker.payment_status_fields(payment)
                for receipt in picker.payment_codes(payment, documents):
                    codes.setdefault(picker.fingerprint(receipt), []).append(pid)
                if _settled_at(payment, oid) is not None:
                    approved.add(pid)
            cached = {"evidence": evidence, "codes": codes, "approved": list(approved),
                      "transactions": transactions, "checked_at": checked_at}
        except (picker.LookupUnavailable, ValueError, TypeError, AttributeError, InvalidOperation):
            return None, True
        if redis is not None:
            try:
                await redis.set(key, json.dumps(cached), ex=60)
            except Exception:
                log.warning("Could not cache inbox receipt evidence")
    evidence = cached["evidence"]
    state = evidence.get("review_state") if evidence else None
    # A cached positive can be invalidated by a reversal or refund without a
    # synchronous cache event. Only a fresh Hub read can establish Paid.
    if not verify and evidence and not state:
        return None, True
    matches = cached["codes"].get(picker.fingerprint(saved["receipt"])) == [saved["payment_id"]]
    transaction = cached["transactions"].get(str(saved["payment_id"])) if matches else None
    status = {"hub_transaction": transaction} if transaction else {}
    if state in {"cancelled", "refunded"}:
        return {**evidence, **status}, False
    if not matches:
        return {"review_state": "receipt_needed"}, False
    if evidence and (saved["payment_id"] in cached["approved"] or state == "awaiting"):
        return {**evidence, **status}, False
    # Preserve a verified partial balance while the linked payment is unapproved.
    if evidence and state == "partial":
        return {**evidence, "review_state": "awaiting", **status}, False
    # No positive order-level evidence must never be interpreted as Paid.
    return {"review_state": "awaiting", **status}, False


def _exact_key(phone, reference):
    return "inbox:exact-order:v1:" + picker.fingerprint(f"{phone}:{reference}")


async def check_exact_order(client, redis, phone, reference):
    """Share reduced, short-lived evidence without storing contact or receipt data."""
    try:
        order = await picker.exact_order(client, phone, reference)
        if order is None:
            result = {"state": "missing"}
        else:
            oid, number = order["id"], order["order_number"]
            result = {
                "state": "matched", "hub_id": oid, "reference": number,
                "evidence": _checked_review_detail(order, oid, number),
                "status": order.get("status"), "payment_status": order.get("payment_status"),
                "fulfillment_status": order.get("fulfillment_status") or order.get("fulfilment_status"),
                "total_amount": order.get("total_amount"), "currency_code": order.get("currency_code"),
            }
    except (picker.LookupUnavailable, ValueError, TypeError, AttributeError, InvalidOperation):
        result = {"state": "unavailable"}
    if redis is not None:
        try:
            await redis.set(_exact_key(phone, reference), json.dumps(result),
                            ex=20 if result["state"] == "unavailable" else 60)
        except Exception:
            log.warning("Could not cache inbox exact order check")
    return result


async def _exact_checks(client, redis, pairs, verify):
    results = {}
    if redis is not None and not verify:
        try:
            for start in range(0, len(pairs), 128):
                group = pairs[start:start + 128]
                values = await redis.mget([_exact_key(*pair) for pair in group])
                for pair, value in zip(group, values, strict=True):
                    cached = json.loads(value) if value else None
                    if isinstance(cached, dict) and cached.get("state") in {"matched", "missing", "unavailable"}:
                        evidence = cached.get("evidence")
                        # A reversal or refund may have happened after a cached
                        # approval. Only a fresh Hub read can establish Paid.
                        if (cached.get("state") == "matched" and isinstance(evidence, dict)
                                and evidence and not evidence.get("review_state")):
                            results[pair] = {"state": "unavailable"}
                        else:
                            results[pair] = cached
        except Exception:
            log.warning("Could not read inbox exact order checks")
    if not verify:
        return results
    pending = [pair for pair in pairs if pair not in results]
    if len(pending) > BATCH and redis is not None:
        try:
            cursor = await redis.get(_EXACT_CURSOR)
            if isinstance(cursor, bytes):
                cursor = cursor.decode()
            cut = next((i + 1 for i, pair in enumerate(pairs) if _exact_key(*pair) == cursor), 0)
            pending = [pair for pair in pairs[cut:] + pairs[:cut] if pair not in results]
            await redis.set(_EXACT_CURSOR, _exact_key(*pending[BATCH - 1]), ex=3600)
        except Exception:
            log.warning("Could not advance inbox exact order discovery")
    batch = pending[:BATCH]
    answers = await asyncio.gather(*(check_exact_order(client, redis, *pair) for pair in batch))
    results.update(zip(batch, answers, strict=True))
    return results


_LINK = "staff_payment_link"


async def _claims(db, message_id=None, *, include_picker=False):
    # Source each row directly from the customer's message, even if the
    # optional timeline write failed. Never infer payment from a deal hold.
    m, c = Message, Conversation
    source = reports.message_source()
    # A direct reply to an order-specific Hub update carries a trustworthy
    # reference even when the customer typed only "I paid". Never parse a
    # quoted snippet supplied by a channel, or borrow a neighbouring message.
    parent = aliased(Message)
    note_report = reports.historical_note_report()
    stmt = (select(m.id, c.id, c.person_id, m.created_at, source, m.raw_meta[_LINK],
                   parent.raw_meta["reference"].astext, m.raw_meta[reports.EVIDENCE_KEY],
                   reports.saved_translation(source), note_report)
            .join_from(m, c, m.conversation_id == c.id)
            .outerjoin(parent, and_(parent.id == m.reply_to_id, parent.conversation_id == c.id,
                                    parent.direction == "outbound", parent.sender != "user",
                                    parent.raw_meta["source"].astext == "hub_events",
                                    or_(parent.person_id.is_(None), parent.person_id == c.person_id)))
            .where(*reports.eligible_source(source), reports.candidate_filter(source, note_report)))
    if message_id is not None:
        stmt = stmt.where(m.id == message_id)
    claims = {}
    result = await db.stream(stmt.execution_options(yield_per=256))
    async for mid, cid, pid, at, text, link, parent_ref, marker, translation, noted in result:
        quote = reports.report_quote(text, at, marker, translation, noted)
        if quote:
            claims[mid] = dict(claim_id=str(mid), conversation_id=str(cid), person=str(pid or cid),
                               _link=link, _parent=parent_ref,
                               at=at.isoformat(), quote=quote, reference=None)
    if not claims:
        return []
    # Restrict suggestions to orders belonging to the verified identity.
    people = {r["person"] for r in claims.values() if r["person"] != r["conversation_id"]}
    chats = {r["conversation_id"] for r in claims.values()}
    handles = select(c.wa_id).where(c.id.in_(chats), c.channel == "whatsapp", c.wa_id.is_not(None))
    o = OrderEvent
    ids = set((await db.scalars(select(o.hub_order_id).where(
        o.hub_order_id.is_not(None),
        or_(o.person_id.in_(people), and_(o.person_id.is_(None), o.channel == "whatsapp",
                                          o.wa_id.in_(handles)))))).all())
    refs = {}
    for oid, (number, cid, pid) in (await _linked(db, ids)).items():
        if number:
            refs.setdefault(str(pid or cid), {}).setdefault(number.upper(), []).append((oid, number))
    for row in claims.values():
        link, parent_ref = row.pop("_link"), row.pop("_parent")
        own = refs.get(row["person"], {})
        options = {k: v[0] for k, v in own.items() if len(v) == 1}
        text = row["quote"]
        words = re.findall(r"[A-Z0-9]+(?:[-/][A-Z0-9]+)*", text.upper())
        candidates = {w for w in words if re.match(r"^[A-Z]+[-/]?\d", w)}
        if isinstance(parent_ref, str) and parent_ref:
            candidates.add(parent_ref.upper())
        match = None
        if len(text) < 500 and len(candidates) == 1:
            match = options.get(next(iter(candidates)))
        if isinstance(link, dict):
            if (link.get("picker") is True and link.get("person") == row["person"]
                    and picker.order_id(link.get("id")) and isinstance(link.get("number"), str)
                    and link["number"] and isinstance(link.get("phone_key"), str)):
                match = (link["id"], link["number"])
                row["linked_by_staff"] = True
                row["picker_linked"] = True
                row["link_version"] = link.get("at")
                if include_picker:
                    row["_picker_link"] = link
            saved = options.get(str(link.get("number")).upper())
            if not row.get("picker_linked") and saved and link.get("id") == saved[0] and link.get("person") == row["person"]:
                match = saved
                row["linked_by_staff"] = True
        if match:
            row["hub_id"], row["reference"] = match
        elif include_picker and len(text) < 500:
            exact = picker.order_references(text)
            if parent_ref:
                exact.add(picker.reference_key(parent_ref))
            if len(exact) == 1:
                row["_exact_reference"] = next(iter(exact))
        # An exact reference mentioned by the customer can still be wrong.
        # The mismatch picker can offer only other orders for this same person.
        current_id = match[0] if match else None
        row["suggestions"] = [
            {"id": oid, "number": number}
            for oid, number in sorted(options.values(), reverse=True)
            if oid != current_id
        ]
    return list(claims.values())


async def link_claim(db, message_id, order_id, agent_id, previous=None, *,
                     from_picker=False, reference="", receipt="", link_version=None):
    """Link one claim only. Serialize competing edits and recheck ownership."""
    receipt = picker.reference_key(receipt)
    chosen = phone = person = payment_id = None
    if from_picker:
        claims = await _claims(db, message_id)
        if len(claims) != 1 or (order_id is None and not receipt):
            return False
        person = claims[0]["person"]
        phone = await picker.claim_phone(db, claims[0])
        result = await picker.lookup(phone, reference, receipt, expected_order_id=order_id if receipt else None)
        options = [o for o in result["orders"] if o["selectable"] and (order_id is None or o["id"] == order_id)]
        if result["state"] not in {"ok", "receipt_matched"}:
            raise picker.LookupBlocked(result["state"])
        if result["state"] == "receipt_matched" and not options and order_id is not None:
            raise picker.LookupBlocked("reference_conflict")
        if len(options) != 1:
            return False
        chosen = options[0]
        order_id = chosen["id"]
        payment_id = result.get("_payment_id")
        if not receipt:
            # History and order detail have separate Hub scopes.
            async with httpx.AsyncClient(timeout=5) as client:
                detail = await picker.order_detail(client, order_id, chosen["number"])
            if not picker.viable_order(detail):
                return False
    if from_picker:
        from app.services import purchase_link
        await purchase_link.lock_phone(db, phone)
    msg = await db.scalar(select(Message).where(Message.id == message_id)
                          .with_for_update().execution_options(populate_existing=True))
    if msg is None or not isinstance(msg.raw_meta, (dict, type(None))):
        return False
    claims = await _claims(db, message_id)
    if len(claims) != 1:
        return False
    claim = claims[0]
    current = claim.get("hub_id") if claim.get("linked_by_staff") else None
    if not from_picker and current == order_id and current is not None:
        return True
    if current != previous:
        return False
    if (from_picker or link_version is not None) and claim.get("link_version") != link_version:
        return False
    meta = dict(msg.raw_meta or {})
    if from_picker:
        if person != claim["person"] or phone != await picker.claim_phone(db, claim):
            return False
        meta[_LINK] = {"id": order_id, "number": chosen["number"], "person": person,
                       "by": str(agent_id), "at": datetime.now(timezone.utc).isoformat(),
                       "picker": True, "phone_key": picker.fingerprint(phone),
                       "receipt": receipt or None, "payment_id": payment_id,
                       "purchase_paid": chosen.get("status") in ("paid", "completed", "settled"),
                       "purchase_seen": {"v": chosen.get("status"), "at": datetime.now(timezone.utc).isoformat(),
                                         "occurred": False}}
    elif order_id is None and current is not None:
        meta.pop(_LINK, None)
    else:
        chosen = next((o for o in claim.get("suggestions", []) if o["id"] == order_id), None)
        if not chosen:
            return False
        meta[_LINK] = {**chosen, "person": claim["person"], "by": str(agent_id),
                       "at": datetime.now(timezone.utc).isoformat()}
    # Once staff links a report discovered through a cached translation or an
    # old state note, keep its source-grounded evidence even if that cache or
    # activity history is later removed. Direct legacy reports need no marker.
    if order_id is not None and msg.created_at >= reports.REVIEW_START:
        source = reports.original_words(msg)
        quote = claim.get("quote")
        if (source and quote and quote in source and not reports.explicit_payment_claim(source)
                and not reports.semantic_quote(meta.get(reports.EVIDENCE_KEY), source)):
            meta[reports.EVIDENCE_KEY] = reports.make_marker(source, quote, "staff_link", agent_id=agent_id)
    msg.raw_meta = meta or None
    if from_picker:
        from app.services import purchase_link
        await purchase_link.on_staff_link(db, msg)
    await db.commit()
    return True


async def _discovery(db, redis):
    """Index eligible Neema order IDs only. A hint can request verification,
    never supply the approval. Missing mirrors include older, completed orders.
    """
    o = OrderEvent
    pairs = (await db.execute(
        select(o.hub_order_id, o.hub_order_number).where(
            o.hub_order_id.is_not(None),
            func.coalesce(o.hub_payment_status, "").notin_(PAID_HINTS)
        ).distinct().order_by(o.hub_order_id)
    )).all()
    candidates, unchecked, incomplete = [], [], False
    if not pairs or redis is None:
        return [], [], bool(pairs)
    # Read in bounded Redis requests. A changed order reference needs a fresh check.
    for offset in range(0, len(pairs), 256):
        group = pairs[offset:offset + 256]
        keys = [f"{_SCAN}:order:{oid}:{number}" for oid, number in group]
        hints = await redis.mget(keys)
        for (oid, number), key, hint in zip(group, keys, hints, strict=True):
            if not number:
                incomplete = True
            elif hint in ("candidate", b"candidate", "confirm", b"confirm"):
                candidates.append(oid)
            elif hint not in ("checked_v2", b"checked_v2"):
                # Old "negative" hints combined ordinary unpaid orders with
                # automatic payments and approval work; check them once again.
                incomplete = True
                if hint not in ("retry", b"retry"):
                    unchecked.append((oid, number, key))
    return candidates, unchecked, incomplete


async def _discover_batch(redis, maker):
    """Only while requested by the staff payment view. No lifecycle events,
    order writes, customer messages or model calls. One lease across workers.
    """
    if not await redis.get(_REQUESTED) or not await redis.set(_SCAN + ":lease", "1", nx=True, ex=30):
        return
    async with maker() as db:
        _, unchecked, incomplete = await _discovery(db, redis)
    if not unchecked:
        if not incomplete:
            await redis.delete(_REQUESTED)
        return
    # Rotate after each batch so repeated timeouts on the first page cannot
    # starve older or newer orders. Restarting without a cursor is safe.
    cursor = int(await redis.get(_SCAN + ":cursor") or 0)
    batch = sorted(unchecked, key=lambda row: (row[0] <= cursor, row[0]))[:BATCH]
    await redis.set(_SCAN + ":cursor", str(batch[-1][0]), ex=3600)
    # Release the DB session before any HTTP. Negative results expire, and a
    # timeout cannot mark an order unpaid or block the rest of the queue.
    async with httpx.AsyncClient(timeout=5, limits=httpx.Limits(max_connections=4)) as client:
        async def check(oid, number, key):
            evidence, missing = await _verify(client, redis, oid, number, True)
            if missing:
                hint = "retry"
            elif evidence and not evidence.get("review_state"):
                hint = "candidate"
            elif evidence and evidence.get("hub_payment_pending"):
                hint = "confirm"
            else:
                hint = "checked_v2"
            # Discovery hints select work; they can never grant approval.
            await redis.set(key, hint, ex=300 if missing else
                            (7 * 86400 if hint == "candidate" else 6 * 3600))

        await asyncio.gather(*(check(*row) for row in batch))


async def discovery_loop(redis):
    from app.database import AsyncSessionLocal
    while True:
        await asyncio.sleep(30)
        if redis is None or not settings.hub_api_token or not settings.hub_api_url:
            continue
        try:
            await asyncio.wait_for(_discover_batch(redis, AsyncSessionLocal), timeout=25)
        except Exception:
            log.warning("Payment discovery unavailable, retrying on the next tick")


async def payment_page(db, redis, before, verify):
    # Prefer the exact originating deal. Only a unique, linked channel can
    # stand in for a missing deal. Never join by a customer's name.
    o = OrderEvent
    remaining = None
    try:
        extra, unchecked, incomplete = await _discovery(db, redis)
        if verify and incomplete and redis is not None:
            # A passive chat badge must never trigger a Hub scan.
            await redis.set(_REQUESTED, "1", ex=3600)
            remaining = len(unchecked) or None
    except Exception:
        log.warning("Incomplete payment discovery index")
        extra, incomplete = [], True
    candidates = (select(o.hub_order_id).where(
        or_(o.hub_payment_status.in_(PAID_HINTS), o.hub_order_id.in_(extra)),
        o.hub_order_id.is_not(None)).distinct().order_by(o.hub_order_id.desc()).limit(BATCH + 1))
    if before is not None:
        candidates = candidates.where(o.hub_order_id < before)
    ids = list((await db.scalars(candidates)).all())
    items = await _claims(db, include_picker=True) if before is None else []
    # Check the exact claim orders independently of the history cursor. A late
    # message can refer to an already paid order, even one outside this page.
    targets = {r["hub_id"] for r in items if r.get("hub_id") and not r.get("picker_linked")}
    wanted = set(ids[:BATCH]) | targets
    linked = await _linked(db, wanted)
    incomplete |= len(linked) != len(wanted)
    paid = {}
    exact_refs = [(claim, claim.pop("_exact_reference")) for claim in
                  sorted(items, key=lambda row: row["at"], reverse=True) if claim.get("_exact_reference")]
    phone_claims = [claim for claim in items if claim.get("_picker_link")] + [claim for claim, _ in exact_refs]
    current_phones = await picker.claim_phones(db, phone_claims)
    exact_targets = {claim["claim_id"]: (phone, ref) for claim, ref in exact_refs
                     if (phone := current_phones.get(claim["conversation_id"]))}
    async with httpx.AsyncClient(timeout=5, limits=httpx.Limits(max_connections=4)) as client:
        # Four simultaneous requests, bounded wait even if Hub is unhealthy.
        # Cached confirmations are reused across screens. A timeout is unknown.
        async def check(oid):
            number, cid, pid = linked[oid]
            evidence, missing = await _verify(client, redis, oid, number, verify)
            return oid, (number, cid, str(pid or cid), evidence, missing)

        async def match_receipts(batch):
            results = await asyncio.gather(*(
                _verify_picker(client, redis, claim["hub_id"], claim["reference"], saved, verify)
                for claim, saved in batch
            ))
            return {claim["claim_id"]: result for (claim, _), result in zip(batch, results, strict=True)}

        claim_checks = {}
        receipt_targets = []
        for claim in items:
            saved = claim.pop("_picker_link", None)
            if not saved:
                continue
            phone = current_phones.get(claim["conversation_id"])
            claim["review_state"] = "receipt_needed"
            if not phone or picker.fingerprint(phone) != saved["phone_key"]:
                claim["review_state"] = "unavailable"
                continue
            if saved.get("receipt") and picker.order_id(saved.get("payment_id")):
                claim["review_state"] = "awaiting"
                receipt_targets.append((claim, saved))

        checks = {}
        exact_checks = {}
        exact_pairs = list(dict.fromkeys(exact_targets.values()))
        ordered = sorted(linked, key=lambda k: (k not in targets, -k))
        try:
            async with asyncio.timeout(10):
                # Verify newly saved receipts first so a slow order-history sweep
                # cannot leave the report in Pending after a successful save.
                receipt_targets.sort(key=lambda target: target[1].get("at", ""), reverse=True)
                claim_checks.update(await match_receipts(receipt_targets[:BATCH]))
                if exact_pairs:
                    exact_checks = await _exact_checks(client, redis, exact_pairs, verify)
                for start in range(0, len(ordered), BATCH):
                    batch = ordered[start:start + BATCH]
                    checks.update(await asyncio.gather(*(check(oid) for oid in batch)))
                for start in range(BATCH, len(receipt_targets), BATCH):
                    claim_checks.update(await match_receipts(receipt_targets[start:start + BATCH]))
        except TimeoutError:
            log.warning("Hub review time budget reached; remaining evidence unavailable")
            incomplete = True
    for oid, (number, cid, person, evidence, missing) in checks.items():
        incomplete |= missing
        if evidence and not evidence.get("review_state"):
            paid[oid] = dict(conversation_id=str(cid), person=person, order=number, hub_id=oid, **evidence)
    incomplete |= verify and len(exact_checks) < len(exact_pairs)
    unresolved = []
    for claim in items:
        exact = exact_checks.get(exact_targets.get(claim["claim_id"]), {})
        if exact.get("state") == "matched":
            claim.update(hub_id=exact["hub_id"], reference=exact["reference"], review_state="awaiting")
            claim_checks[claim["claim_id"]] = (exact["evidence"], False)
        elif exact.get("state") == "unavailable":
            claim["review_state"] = "unavailable"
            incomplete = True
        oid = claim.get("hub_id")
        if claim.get("picker_linked") or exact.get("state") == "matched":
            result = claim_checks.get(claim["claim_id"])
            if result is None:
                if claim["review_state"] == "awaiting" and verify:
                    claim["review_state"] = "unavailable"
            else:
                evidence, missing = result
                if missing:
                    claim["review_state"] = "unavailable"
                    incomplete = True
                elif evidence and not evidence.get("review_state"):
                    claim.pop("review_state")
                    existing = paid.get(oid)
                    if existing and (existing["person"] != claim["person"] or existing["order"] != claim["reference"]):
                        claim["review_state"] = "unavailable"
                    else:
                        target = paid.setdefault(oid, dict(
                            conversation_id=claim["conversation_id"], person=claim["person"],
                            order=claim["reference"], hub_id=oid, **evidence,
                        ))
                        target.setdefault("reports", []).append(claim)
                        continue
                elif evidence:
                    claim.update(evidence)
            unresolved.append(claim)
            continue
        if oid not in checks:
            if oid:
                claim["review_state"] = "unavailable"
            unresolved.append(claim)
            continue
        number, cid, person, evidence, missing = checks[oid]
        if person != claim["person"] or number != claim["reference"] or missing:
            claim["review_state"] = "unavailable"
        elif oid in paid:
            # Keep the actual claim in its original thread for audit and unlink.
            paid[oid].setdefault("reports", []).append(claim)
            continue
        elif evidence:
            claim.update(evidence)
        unresolved.append(claim)
    represented = {(claim.get("hub_id"), claim.get("reference"), claim.get("person"))
                   for claim in unresolved if claim.get("review_state") in {"awaiting", "partial"}}
    hub_confirm = []
    for oid, (number, cid, person, evidence, missing) in checks.items():
        if (not missing and evidence and evidence.get("hub_payment_pending")
                and evidence.get("review_state") in {"awaiting", "partial"}
                and (oid, number, person) not in represented):
            row = dict(conversation_id=str(cid), person=person, reference=number, hub_id=oid, **evidence)
            row.setdefault("at", evidence.get("confirmed_at") or evidence.get("hub_checked_at")
                           or datetime.now(timezone.utc).isoformat())
            hub_confirm.append(row)
    rows = unresolved + hub_confirm + list(paid.values())
    if verify:
        # Numbered reports and receipt matches can resolve outside the initial batch.
        additional_ids = {row["hub_id"] for row in rows if row.get("hub_id")} - wanted
        if additional_ids:
            linked.update(await _linked(db, additional_ids))
        await _attach_order_progress(db, rows, linked)
    return {"items": rows, "incomplete": incomplete, "unchecked": remaining,
            "before": ids[BATCH - 1] if len(ids) > BATCH else None}


async def _attach_order_progress(db, rows, linked):
    """Add status from the exact order already scoped to the visible contact."""
    scoped = []
    for row in rows:
        order_id = row.get("hub_id")
        match = linked.get(order_id)
        if match is None:
            continue
        number, conversation_id, person_id = match
        if number == (row.get("order") or row.get("reference")) and row["person"] == str(person_id or conversation_id):
            scoped.append((row, (order_id, number)))
    refs = {ref for _, ref in scoped}
    if not refs:
        return

    progress = {}
    checkout = CheckoutAttempt
    checkouts = select(checkout.hub_order_id, checkout.hub_order_number, func.max(checkout.completed_at)).where(
        tuple_(checkout.hub_order_id, checkout.hub_order_number).in_(refs), checkout.state == "placed",
        checkout.completed_at.is_not(None),
    ).group_by(checkout.hub_order_id, checkout.hub_order_number)
    for order_id, number, completed_at in (await db.execute(checkouts)).all():
        progress[(order_id, number)] = {"checkout_recorded_at": completed_at.isoformat()}

    event = HubEventRecord
    events = select(
        event.hub_order_id, event.order_number, event.received_at,
        event.state, event.effect, event.next_attempt_at,
    ).where(
        tuple_(event.hub_order_id, event.order_number).in_(refs),
        event.type.in_(("order.paid", "payment.partial")),
    ).distinct(event.hub_order_id, event.order_number).order_by(
        event.hub_order_id, event.order_number,
        func.coalesce(event.occurred_at, event.received_at).desc(), event.received_at.desc(), event.id.desc(),
    )
    for order_id, number, received_at, state, effect, retry_at in (await db.execute(events)).all():
        if effect in {"ambiguous", "no_order"} or (state == "failed" and effect is None):
            status = "needs_review"
        elif effect in {"applied", "stale"}:
            status = effect
        elif state == "received":
            status = "retrying" if retry_at else "received"
        else:
            continue
        info = progress.setdefault((order_id, number), {})
        info.update(payment_event_status=status, payment_event_received_at=received_at.isoformat())
        if status == "retrying":
            info["next_retry_at"] = retry_at.isoformat()
    for row, ref in scoped:
        if ref in progress:
            row["order_progress"] = progress[ref]


async def _linked(db, ids):
    if not ids:
        return {}
    o, c = OrderEvent, Conversation
    deal_id = o.state["deal_id"].astext
    rows = (select(o.hub_order_id, o.hub_order_number, c.id, c.person_id)
            .select_from(o).outerjoin(Deal, cast(Deal.id, String) == deal_id)
            .join(c, or_(Deal.conversation_id == c.id,
                         and_(deal_id.is_(None), c.channel == o.channel,
                              or_(and_(o.person_id.is_not(None), c.person_id == o.person_id),
                                  and_(o.person_id.is_(None), c.channel == "whatsapp", c.wa_id == o.wa_id)))))
            .where(o.hub_order_id.in_(ids),
                   or_(o.person_id.is_(None), o.person_id == c.person_id)).distinct())
    links = {}
    for oid, number, cid, pid in (await db.execute(rows)).all():
        links.setdefault(oid, []).append((number, cid, pid))
    return {oid: refs[0] for oid, refs in links.items() if len(refs) == 1 and refs[0][0]}
