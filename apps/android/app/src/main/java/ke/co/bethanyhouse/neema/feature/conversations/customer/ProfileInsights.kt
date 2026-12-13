package ke.co.bethanyhouse.neema.feature.conversations.customer

import ke.co.bethanyhouse.neema.core.util.Fmt
import kotlin.math.roundToInt

// The Insights tab's figures as CustomerSidebar.tsx builds them (#407, #441,
// #459). Pure, so the money rules are unit-tested (ProfileInsightsTest).

/** CustomerSidebar `showOrders`: the viewer may see orders and the server did not withhold them. */
fun showOrders(canSeeOrders: Boolean, profile: CustomerProfile?): Boolean =
    canSeeOrders && profile?.ordersVisible != false

/** `c.amount.toLocaleString()`: grouped, up to three decimals, never a currency sum. */
private fun money(n: Double?): String = Fmt.number(n ?: 0.0)

private fun line(m: CurrencyMoney) = "${m.currency} ${money(m.amount)} · ${m.orders}"

/** One "label → value" row of an Insights card. */
data class InsightRow(val label: String, val value: String)

/**
 * Purchase Summary's rows. With the shop's history: Collected and Open each
 * per currency (one line each), part-paid orders with an unknown balance named
 * as such, and the cancelled count; without it, the older paid / unpaid split.
 */
fun purchaseSummaryRows(p: CustomerProfile, orderCount: Int, totalSpent: Double, lastOrderAt: String?): List<InsightRow> {
    val rows = mutableListOf(
        InsightRow("Total orders", "$orderCount"),
        InsightRow("Total spent", Fmt.currency(totalSpent)),
    )
    val h = p.purchaseHistory
    if (h != null) {
        rows += InsightRow(
            "Collected (paid, of ${p.ordersListed ?: 0} listed)",
            h.collected.takeIf { it.isNotEmpty() }?.joinToString("\n") { line(it) } ?: "—",
        )
        rows += InsightRow(
            "Open balance (unpaid)",
            h.open.takeIf { it.isNotEmpty() }?.joinToString("\n") { c ->
                listOf(
                    if (c.orders != 0) line(c) else "",
                    c.balanceUnknownOrders?.takeIf { it != 0 }?.let {
                        "$it part-paid, balance not known (order total ${c.currency} ${money(c.balanceUnknownOrderTotal)})"
                    } ?: "",
                ).filter { it.isNotEmpty() }.joinToString(" + ")
            } ?: "—",
        )
        if (h.cancelledOrders != 0) rows += InsightRow("Cancelled (not counted)", "${h.cancelledOrders}")
    } else if (p.paidOrders != null) {
        rows += InsightRow("Paid (of ${p.ordersListed ?: 0} listed)", "${p.paidOrders} · ${Fmt.currency(p.paidSpent ?: 0.0)}")
        rows += InsightRow("Unpaid / open", "${p.unpaidOrders ?: 0} · ${Fmt.currency(p.unpaidSpent ?: 0.0)}")
    }
    rows += InsightRow(
        "Avg order value",
        when {
            (p.avgOrderValue ?: 0.0) != 0.0 -> Fmt.currency((p.avgOrderValue ?: 0.0).roundToInt())
            orderCount > 0 -> Fmt.currency((totalSpent / orderCount).roundToInt())
            else -> "—"
        },
    )
    rows += InsightRow(
        "Last order",
        lastOrderAt?.takeIf { Fmt.millis(it) != null }?.let { Fmt.timeAgo(it) } ?: p.lastOrderAt?.let { Fmt.timeAgo(it) } ?: "—",
    )
    rows += InsightRow("Customer since", p.firstSeenAt?.let { Fmt.date(it) } ?: "—")
    return rows
}

/** The notices above Purchase Summary, in order: (text, warning?). */
fun purchaseNotices(h: PurchaseHistory?): List<Pair<String, Boolean>> {
    h ?: return emptyList()
    val out = mutableListOf<Pair<String, Boolean>>()
    if (h.status == "unavailable") out += "The shop's purchase history could not be read just now. The figures below are only orders placed through Neema — this is not a full history." to true
    if (h.status == "none") out += "No purchases on the shop's record under this customer's number." to false
    if (h.unverifiedNumbers != 0) out += "Read under a number the customer gave that is not verified as theirs — confirm it is the same person before relying on this history." to true
    if (h.partial) out += "One of their numbers could not be checked — there may be more orders." to true
    return out
}
