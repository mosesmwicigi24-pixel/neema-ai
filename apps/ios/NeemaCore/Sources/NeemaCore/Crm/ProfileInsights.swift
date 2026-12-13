import Foundation

// The Insights tab's figures as CustomerSidebar.tsx builds them (#407, #441,
// #459); Android ProfileInsights.kt. Pure, so the money rules are unit-tested
// (ProfileInsightsTests).

/// One "label → value" row of an Insights card.
public struct InsightRow: Equatable, Hashable, Sendable {
    public let label: String
    public let value: String
    public init(_ label: String, _ value: String) { self.label = label; self.value = value }
}

public enum ProfileInsights {
    /// CustomerSidebar `showOrders`: the viewer may see orders and the server did not withhold them.
    public static func showOrders(canSeeOrders: Bool, profile: CustomerProfile?) -> Bool {
        canSeeOrders && profile?.ordersVisible != false
    }

    private static func line(_ m: CurrencyMoney) -> String { "\(m.currency) \(Fmt.number(m.amount ?? 0)) · \(m.orders)" }

    /// Purchase Summary's rows. With the shop's history: Collected and Open each per
    /// currency (one line each), part-paid orders with an unknown balance named as
    /// such, and the cancelled count; without it, the older paid / unpaid split.
    public static func purchaseSummaryRows(_ p: CustomerProfile, orderCount: Int, totalSpent: Double, lastOrderAt: String?) -> [InsightRow] {
        var rows = [InsightRow("Total orders", String(orderCount)), InsightRow("Total spent", Fmt.currency(totalSpent))]
        if let h = p.purchaseHistory {
            rows.append(InsightRow("Collected (paid, of \(p.ordersListed ?? 0) listed)",
                                   h.collected.isEmpty ? "—" : h.collected.map(line).joined(separator: "\n")))
            rows.append(InsightRow("Open balance (unpaid)", h.open.isEmpty ? "—" : h.open.map { c in
                [c.orders != 0 ? line(c) : "",
                 (c.balanceUnknownOrders ?? 0) != 0
                    ? "\(c.balanceUnknownOrders!) part-paid, balance not known (order total \(c.currency) \(Fmt.number(c.balanceUnknownOrderTotal ?? 0)))" : ""]
                    .filter { !$0.isEmpty }.joined(separator: " + ")
            }.joined(separator: "\n")))
            if h.cancelledOrders != 0 { rows.append(InsightRow("Cancelled (not counted)", String(h.cancelledOrders))) }
        } else if let paid = p.paidOrders {
            rows.append(InsightRow("Paid (of \(p.ordersListed ?? 0) listed)", "\(paid) · \(Fmt.currency(p.paidSpent ?? 0))"))
            rows.append(InsightRow("Unpaid / open", "\(p.unpaidOrders ?? 0) · \(Fmt.currency(p.unpaidSpent ?? 0))"))
        }
        let avg: String
        if let a = p.avgOrderValue, a != 0 { avg = Fmt.currency(a.rounded()) }
        else if orderCount > 0 { avg = Fmt.currency((totalSpent / Double(orderCount)).rounded()) }
        else { avg = "—" }
        rows.append(InsightRow("Avg order value", avg))
        let last: String
        if let l = lastOrderAt, Fmt.millis(l) != nil { last = Fmt.timeAgo(l) }
        else if let l = p.lastOrderAt { last = Fmt.timeAgo(l) }
        else { last = "—" }
        rows.append(InsightRow("Last order", last))
        rows.append(InsightRow("Customer since", p.firstSeenAt.map { Fmt.date($0) } ?? "—"))
        return rows
    }

    /// The notices above Purchase Summary, in order: (text, warning?).
    public static func purchaseNotices(_ h: PurchaseHistory?) -> [(text: String, warning: Bool)] {
        guard let h = h else { return [] }
        var out: [(text: String, warning: Bool)] = []
        if h.status == "unavailable" { out.append(("The shop's purchase history could not be read just now. The figures below are only orders placed through Neema — this is not a full history.", true)) }
        if h.status == "none" { out.append(("No purchases on the shop's record under this customer's number.", false)) }
        if h.unverifiedNumbers != 0 { out.append(("Read under a number the customer gave that is not verified as theirs — confirm it is the same person before relying on this history.", true)) }
        if h.partial { out.append(("One of their numbers could not be checked — there may be more orders.", true)) }
        return out
    }
}
