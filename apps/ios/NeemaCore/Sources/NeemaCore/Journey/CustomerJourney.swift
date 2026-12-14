import Foundation

// Port of apps/web/src/lib/customerJourney.ts (Android: JourneyLogic.kt) —
// what the Activity panel shows. Pure, tested against the web's own cases
// (CustomerJourneyTests).

/// One line of the Activity ledger: an activity event or a payment record.
public enum JourneyEntry: Equatable, Sendable, Identifiable {
    case activity(ActivityEvent)
    case payment(PaymentEvidence, index: Int)

    public var at: String? {
        switch self {
        case .activity(let e): return e.at
        case .payment(let p, _): return p.at
        }
    }
    public var key: String {
        switch self {
        case .activity(let e): return "a:" + e.id
        case .payment(_, let i): return "p:\(i)"
        }
    }
    public var id: String { key }
    public var event: ActivityEvent? { if case .activity(let e) = self { return e } else { return nil } }
    public var evidence: PaymentEvidence? { if case .payment(let p, _) = self { return p } else { return nil } }
}

public enum CustomerJourney {
    /// Payment status belongs to an order. A linked profile or another chat is
    /// insufficient, and an older confirmation must never conceal a new claim.
    /// The newest claim leads, then the staff-confirmed orders, newest first.
    public static func threadEvidence(_ lists: EvidenceLists, id: String, person: String? = nil) -> [PaymentEvidence] {
        let who = (person ?? "").isEmpty ? id : person!
        func matches(_ e: PaymentEvidence) -> Bool { e.conversationId == id && e.person == who }
        func newest(_ rows: [PaymentEvidence]) -> [PaymentEvidence] {
            Array(rows.enumerated()).sorted { a, b in
                let ta = InboxEvidence.millis(a.element.at) ?? Int64.min, tb = InboxEvidence.millis(b.element.at) ?? Int64.min
                return ta != tb ? ta > tb : a.offset < b.offset
            }.map { $0.element }
        }
        let paid = lists.paid.filter { e in
            matches(e) || (e.person == who && (e.reports ?? []).contains { $0.conversationId == id })
        }
        return newest(lists.pending.filter(matches)) + newest(paid)
    }

    /// The events a viewer without order access still sees, under fixed words (the API strips free text).
    static let safeLabels: [String: String] = [
        "intercept": "Picked up by staff", "release": "Released to Neema", "transfer": "Transferred",
        "escalated": "Escalated", "pause": "Paused", "stage": "Lead stage updated", "call": "Call",
        "customer_state": "Customer status updated", "commitment": "Commitment updated",
        "geography": "Location updated", "promise": "Follow-up commitment", "deal": "Deal updated",
        "checkin_planned": "Check-in planned", "checkin_sent": "Check-in sent", "checkin_vetoed": "Check-in vetoed",
        "checkin_failed": "Check-in failed", "checkin_needs_approval": "Check-in awaiting approval",
    ]

    private static func full(_ s: String, _ pattern: String) -> Bool {
        s.range(of: pattern, options: .regularExpression) != nil
    }

    /// The ledger covers the customer; the conversation itself holds the transcript.
    /// Chat flags and Neema's technical steps are left out. Without order access only
    /// the safe kinds remain, relabelled, plus a website enquiry's reference and its
    /// source chat — never an order, an amount or a Hub customer link. Sorted by
    /// absolute time; an event with no readable time sorts first.
    public static func entries(_ events: [ActivityEvent], _ evidence: [PaymentEvidence], ordersAllowed: Bool = true) -> [JourneyEntry] {
        var shown = events.filter { $0.kind != "flag" && $0.level != "technical" }
        var payments = evidence
        if !ordersAllowed {
            // Protect against stale data during a role change too.
            payments = []
            let safe = shown.compactMap { e -> ActivityEvent? in
                guard let label = safeLabels[e.kind] else { return nil }
                return ActivityEvent(id: e.id, kind: e.kind, label: label, at: e.at)
            }
            let enquiries = shown.filter { $0.kind == "website_handoff" }.map { e -> ActivityEvent in
                var out = ActivityEvent(id: e.id, kind: e.kind, label: "Website enquiry linked", at: e.at)
                if let d = e.detail, full(d, "^ENQ-[0-9A-F]{16}$") { out.detail = d }
                if let s = e.sourceConversationId, full(s, "^[0-9a-fA-F-]{36}$") { out.sourceConversationId = s }
                return out
            }
            shown = safe + enquiries
        }
        let rows: [JourneyEntry] = shown.map { .activity($0) } + payments.enumerated().map { .payment($0.element, index: $0.offset) }
        // A stable sort, as Array.prototype.sort is: equal times keep their order.
        return Array(rows.enumerated()).sorted { a, b in
            let ta = InboxEvidence.millis(a.element.at) ?? Int64.min, tb = InboxEvidence.millis(b.element.at) ?? Int64.min
            return ta != tb ? ta < tb : a.offset < b.offset
        }.map { $0.element }
    }
}
