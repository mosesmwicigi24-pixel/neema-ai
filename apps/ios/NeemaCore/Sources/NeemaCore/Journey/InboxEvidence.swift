import Foundation

// Port of apps/web/src/lib/inboxEvidence.ts (Android: InboxEvidence.kt) —
// read-only Hub payment evidence. Pure, tested against the web's own cases
// (InboxEvidenceTests).

/// The two lists the desk and the thread read: customers' reports and staff-confirmed orders.
public struct EvidenceLists: Equatable, Sendable {
    public var pending: [PaymentEvidence]
    public var paid: [PaymentEvidence]
    public init(pending: [PaymentEvidence], paid: [PaymentEvidence]) { self.pending = pending; self.paid = paid }
}

public enum HubRecord: Sendable { case order, customer }

public enum PaymentSort: String, CaseIterable, Sendable {
    case dispatch = "Dispatch first", newest = "Newest first", oldest = "Oldest first"
    public var label: String { rawValue }
    /// The sort button's cycle: Dispatch → Newest → Oldest → (paid: Dispatch | pending: Newest).
    public func next(paid: Bool) -> PaymentSort {
        switch self {
        case .dispatch: return .newest
        case .newest: return .oldest
        case .oldest: return paid ? .dispatch : .newest
        }
    }
}

public enum InboxEvidence {
    /// `Date.parse`: epoch millis, or nil where the web gets NaN.
    public static func millis(_ at: String?) -> Int64? { Fmt.millis(at) }

    private static func present(_ s: String?) -> Bool { !(s ?? "").isEmpty }
    private static func blank(_ s: String?) -> Bool { (s ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }

    /// A report whose Hub order was cancelled or refunded: shown apart, never pending.
    public static func closedReport(_ row: PaymentEvidence) -> Bool {
        row.reviewState == "cancelled" || row.reviewState == "refunded"
    }

    public static func splitEvidence(_ rows: [PaymentEvidence]) -> EvidenceLists {
        // An order verified for a claim may also occur on a later history page.
        // Keep the first copy with the report links and never count it twice.
        var seen = Set<Int64>()
        let paid = rows.filter { row in
            if !present(row.order) || present(row.reviewState) { return false }
            guard let id = row.hubId else { return true }
            return seen.insert(id).inserted
        }
        let pending = rows.filter { claim in
            if present(claim.order) || closedReport(claim) { return false }
            // The server checks the full order identity. Never use the order number
            // from a different page to override an unresolved server decision.
            if present(claim.claimId) { return true }
            let claimAt = millis(claim.at)
            return !paid.contains { p in
                guard let pAt = millis(p.at), let cAt = claimAt else { return false }
                return p.person == claim.person && p.order == claim.reference && pAt >= cAt
            }
        }
        return EvidenceLists(pending: pending, paid: paid)
    }

    /// What the Hub says about this payment, in the web's words.
    public static func hubStatus(_ row: PaymentEvidence) -> String {
        switch row.reviewState {
        case "refunded": return "Refunded"
        case "cancelled": return "Cancelled"
        case "unavailable": return "Check unavailable"
        case "partial": return "Part paid"
        case "awaiting": return "Awaiting confirmation"
        default: return present(row.order) ? "Fully paid" : present(row.reference) ? "Awaiting confirmation" : "Order not linked"
        }
    }

    /// Never infer fulfilment from the payment. Unknown states stay visible.
    public static func dispatchPriority(_ row: PaymentEvidence) -> Int {
        if !present(row.order) || present(row.reviewState) { return 2 }
        if ["Delivered", "Completed", "Dispatched", "Shipped"].contains(row.fulfillment ?? "") { return 2 }
        return row.fulfillment == "Ready" ? 0 : 1
    }

    /// The exact Hub record — an order's staff page or a customer's admin page; nil for anything not a safe id ≥ 1.
    public static func hubRecordHref(_ record: HubRecord, _ id: Int64?, hub: String = OrderUi.HUB_URL) -> String? {
        guard let id = id, id >= 1, id <= HubId.maxSafeInteger else { return nil }
        var base = hub
        while base.hasSuffix("/") { base.removeLast() }
        return base + (record == .order ? "/handoff/orders/" : "/admin/sales/customers/") + String(id)
    }

    /// Hub's till and order receipt both print order_number. Route by the verified
    /// numeric ID, never by customer text, an external payment ref or a public token.
    public static func hubOrderHref(_ row: PaymentEvidence, hub: String = OrderUi.HUB_URL) -> String? {
        let verified: Bool
        if present(row.order) {
            verified = !present(row.reviewState) && !blank(row.order)
        } else {
            verified = !blank(row.reference) &&
                (row.reviewState == "awaiting" || row.reviewState == "partial" || closedReport(row))
        }
        return verified ? hubRecordHref(.order, row.hubId, hub: hub) : nil
    }

    public static func hubReceiptHref(_ row: PaymentEvidence, hub: String = OrderUi.HUB_URL) -> String? {
        present(row.order) ? hubOrderHref(row, hub: hub) : nil
    }

    /// CustomerJourney.tsx `description`: the order line, or the number the customer named.
    public static func description(_ e: PaymentEvidence) -> String {
        if present(e.order) { return [e.order, e.currency, e.amount].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ") }
        return present(e.reference) ? e.reference! : "No linked order in these results"
    }

    /// The link text for a row's order: a confirmed receipt, or the order a report names.
    public static func orderLabel(_ row: PaymentEvidence) -> String {
        (present(row.order) && !present(row.reviewState) ? "Receipt " : "Order ") + (present(row.order) ? row.order! : (row.reference ?? ""))
    }

    /// SunriseInbox.tsx `amount`: the Hub's exact decimal grouped by thousands, never through a float.
    public static func amount(_ currency: String?, _ value: String?) -> String {
        guard let currency = currency, !currency.isEmpty, let value = value, !value.isEmpty else { return "Amount unavailable" }
        let parts = value.split(separator: ".", omittingEmptySubsequences: false)
        let whole = String(parts[0])
        let cents = parts.count > 1 ? String(parts[1]) : ""
        // `\B(?=(\d{3})+(?!\d))` on the whole part: a comma before every run of three digits ending the number.
        var grouped = ""
        let chars = Array(whole)
        for (i, ch) in chars.enumerated() {
            let rest = chars[i...]
            let digitsAfter = rest.dropFirst().prefix { $0.isNumber }.count
            let endsNumber = rest.dropFirst().count == digitsAfter
            if i > 0, chars[i - 1].isNumber, ch.isNumber, endsNumber, (digitsAfter + 1) % 3 == 0 { grouped.append(",") }
            grouped.append(ch)
        }
        let showCents = !cents.isEmpty && !cents.allSatisfy { $0 == "0" }
        return currency + " " + grouped + (showCents ? "." + cents : "")
    }

    /// The desk's search: name, order, reference, quotes, methods, fulfilment and Hub status.
    public static func matches(_ r: PaymentEvidence, term: String, channel: String = "all") -> Bool {
        if channel != "all" && r.channel != channel { return false }
        let t = term.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if t.isEmpty { return true }
        let fields: [String?] = [r.name, r.order, r.reference, r.quote] + (r.reports ?? []).map { $0.quote } +
            (r.methods ?? []).map { Optional($0) } + [r.fulfillment, hubStatus(r)]
        return fields.contains { ($0 ?? "").lowercased().contains(t) }
    }

    /// PaymentList's order: dispatch priority first when asked, then by time.
    public static func sort(_ rows: [PaymentEvidence], _ sort: PaymentSort) -> [PaymentEvidence] {
        let indexed = Array(rows.enumerated())
        return indexed.sorted { a, b in
            if sort == .dispatch {
                let d = dispatchPriority(a.element) - dispatchPriority(b.element)
                if d != 0 { return d < 0 }
            }
            let ta = millis(a.element.at) ?? 0, tb = millis(b.element.at) ?? 0
            if ta != tb { return sort == .oldest ? ta < tb : ta > tb }
            return a.offset < b.offset
        }.map { $0.element }
    }
}
