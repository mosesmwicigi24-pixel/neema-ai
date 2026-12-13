package ke.co.bethanyhouse.neema.feature.conversations.customer

import ke.co.bethanyhouse.neema.core.model.MAX_SAFE_INTEGER
import ke.co.bethanyhouse.neema.core.model.PaymentEvidence
import ke.co.bethanyhouse.neema.core.util.Fmt
import ke.co.bethanyhouse.neema.feature.orders.HUB_URL

// Port of apps/web/src/lib/inboxEvidence.ts — read-only Hub payment evidence.
// Pure functions, unit-tested against the web's own cases (InboxEvidenceTest).

/** The two lists the desk and the thread read: customers' reports and staff-confirmed orders. */
data class EvidenceLists(val pending: List<PaymentEvidence>, val paid: List<PaymentEvidence>)

/** `Date.parse`: epoch millis, or null where the web gets NaN. */
internal fun evidenceMillis(at: String?): Long? = Fmt.millis(at)

private fun present(s: String?): Boolean = !s.isNullOrEmpty()

/** A report whose Hub order was cancelled or refunded: shown apart, never pending. */
fun closedReport(row: PaymentEvidence): Boolean =
    row.reviewState == "cancelled" || row.reviewState == "refunded"

fun splitEvidence(rows: List<PaymentEvidence>): EvidenceLists {
    // An order verified for a claim may also occur on a later history page.
    // Keep the first copy with the report links and never count it twice.
    val seen = HashSet<Long>()
    val paid = rows.filter { row ->
        if (!present(row.order) || present(row.reviewState)) return@filter false
        val id = row.hubId ?: return@filter true
        seen.add(id)
    }
    val pending = rows.filter { claim ->
        if (present(claim.order) || closedReport(claim)) return@filter false
        // The server checks the full order identity. Never use the order number
        // from a different page to override an unresolved server decision.
        if (present(claim.claimId)) return@filter true
        val claimAt = evidenceMillis(claim.at)
        paid.none { p ->
            val pAt = evidenceMillis(p.at)
            p.person == claim.person && p.order == claim.reference &&
                pAt != null && claimAt != null && pAt >= claimAt
        }
    }
    return EvidenceLists(pending = pending, paid = paid)
}

/** What the Hub says about this payment, in the web's words. */
fun hubStatus(row: PaymentEvidence): String = when (row.reviewState) {
    "refunded" -> "Refunded"
    "cancelled" -> "Cancelled"
    "unavailable" -> "Check unavailable"
    "partial" -> "Part paid"
    "awaiting" -> "Awaiting confirmation"
    else -> if (present(row.order)) "Fully paid" else if (present(row.reference)) "Awaiting confirmation" else "Order not linked"
}

/** Never infer fulfilment from the payment. Unknown states stay visible. */
fun dispatchPriority(row: PaymentEvidence): Int {
    if (!present(row.order) || present(row.reviewState)) return 2
    if ((row.fulfillment ?: "") in setOf("Delivered", "Completed", "Dispatched", "Shipped")) return 2
    return if (row.fulfillment == "Ready") 0 else 1
}

enum class HubRecord { Order, Customer }

/** The exact Hub record — an order's staff page or a customer's admin page; null for anything not a safe id ≥ 1. */
fun hubRecordHref(record: HubRecord, id: Long?, hub: String = HUB_URL): String? {
    if (id == null || id < 1 || id > MAX_SAFE_INTEGER) return null
    val path = if (record == HubRecord.Order) "/handoff/orders/" else "/admin/sales/customers/"
    return hub.trimEnd('/') + path + id
}

// Hub's till and order receipt both print order_number. Route by the verified
// numeric ID, never by customer text, an external payment ref or a public token.
fun hubOrderHref(row: PaymentEvidence, hub: String = HUB_URL): String? {
    val verified = if (present(row.order)) !present(row.reviewState) && row.order!!.isNotBlank()
    else !row.reference.isNullOrBlank() &&
        (row.reviewState == "awaiting" || row.reviewState == "partial" || closedReport(row))
    return if (verified) hubRecordHref(HubRecord.Order, row.hubId, hub) else null
}

fun hubReceiptHref(row: PaymentEvidence, hub: String = HUB_URL): String? =
    if (present(row.order)) hubOrderHref(row, hub) else null

/** CustomerJourney.tsx `description`: the order line, or the number the customer named. */
fun evidenceDescription(e: PaymentEvidence): String =
    if (present(e.order)) listOfNotNull(e.order, e.currency, e.amount).filter { it.isNotEmpty() }.joinToString(" · ")
    else e.reference?.ifEmpty { null } ?: "No linked order in these results"

/** The link text for a row's order: a confirmed receipt, or the order a report names. */
fun hubOrderLabel(row: PaymentEvidence): String =
    (if (present(row.order) && !present(row.reviewState)) "Receipt " else "Order ") + (row.order?.ifEmpty { null } ?: row.reference.orEmpty())

/** SunriseInbox.tsx `amount`: the Hub's exact decimal grouped by thousands, never through a float. */
fun evidenceAmount(currency: String?, value: String?): String {
    if (currency.isNullOrEmpty() || value.isNullOrEmpty()) return "Amount unavailable"
    val whole = value.substringBefore('.')
    val cents = if ('.' in value) value.substringAfter('.').substringBefore('.') else ""
    val grouped = whole.replace(Regex("\\B(?=(\\d{3})+(?!\\d))"), ",")
    return "$currency $grouped" + (if (cents.isNotEmpty() && !cents.all { it == '0' }) ".$cents" else "")
}

/** The desk's search: name, order, reference, quotes, methods, fulfilment and Hub status. */
fun evidenceMatches(r: PaymentEvidence, term: String, channel: String = "all"): Boolean {
    if (channel != "all" && r.channel != channel) return false
    val t = term.trim().lowercase()
    if (t.isEmpty()) return true
    val fields = listOf(r.name, r.order, r.reference, r.quote) + (r.reports ?: emptyList()).map { it.quote } +
        (r.methods ?: emptyList()) + listOf(r.fulfillment, hubStatus(r))
    return fields.any { it?.lowercase()?.contains(t) == true }
}

enum class PaymentSort(val label: String) { Dispatch("Dispatch first"), Newest("Newest first"), Oldest("Oldest first") }

/** The sort button's cycle: Dispatch → Newest → Oldest → (paid: Dispatch | pending: Newest). */
fun PaymentSort.next(paid: Boolean): PaymentSort = when (this) {
    PaymentSort.Dispatch -> PaymentSort.Newest
    PaymentSort.Newest -> PaymentSort.Oldest
    PaymentSort.Oldest -> if (paid) PaymentSort.Dispatch else PaymentSort.Newest
}

/** PaymentList's order: dispatch priority first when asked, then by time. */
fun sortEvidence(rows: List<PaymentEvidence>, sort: PaymentSort): List<PaymentEvidence> {
    val t = { r: PaymentEvidence -> evidenceMillis(r.at) ?: 0L }
    return rows.sortedWith { a, b ->
        val d = if (sort == PaymentSort.Dispatch) dispatchPriority(a) - dispatchPriority(b) else 0
        if (d != 0) d else {
            val newestFirst = t(b).compareTo(t(a))
            if (sort == PaymentSort.Oldest) -newestFirst else newestFirst
        }
    }
}
