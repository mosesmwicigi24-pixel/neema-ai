import Foundation

/// What SunriseInbox.tsx `usePayments` returns (Android `Payments`): the read-only
/// Hub payment evidence the review desk, the thread strip and Activity share.
public struct Payments: Equatable, Sendable {
    /// The viewer may see payment evidence at all (`canSeePayments`: conversations AND orders).
    public var allowed: Bool
    public var pending: [PaymentEvidence]
    public var paid: [PaymentEvidence]
    public var closed: [PaymentEvidence]
    public var incomplete: Bool
    public var loading: Bool
    public var unchecked: Int?
    public var error: Bool
    /// An older Hub page is still unread.
    public var more: Bool

    /// The pages read so far for one agent.
    public struct Page: Equatable, Sendable {
        public var agent: String
        public var items: [PaymentEvidence]
        public var incomplete: Bool
        public var unchecked: Int?
        public var before: Int64?
        public var error: Bool = false
        public var loading: Bool = false
        public init(agent: String, items: [PaymentEvidence], incomplete: Bool, unchecked: Int?, before: Int64?, error: Bool = false, loading: Bool = false) {
            self.agent = agent; self.items = items; self.incomplete = incomplete; self.unchecked = unchecked; self.before = before
            self.error = error; self.loading = loading
        }

        /// The next page appended to these (a "Check older Hub orders" read), or the first page alone.
        public static func merged(agent: String, previous: Page?, got: PaymentReviewPage) -> Page {
            Page(agent: agent, items: (previous?.items ?? []) + got.items, incomplete: got.incomplete || previous?.incomplete == true,
                 unchecked: got.unchecked, before: got.before)
        }

        /// A failed read: nothing stale is kept (a failure or an access change must never show an old approval).
        public static func failed(agent: String) -> Page { Page(agent: agent, items: [], incomplete: true, unchecked: nil, before: nil, error: true) }
    }

    /// The lists as `usePayments` derives them: only rows with an order or the customer's words.
    public static func derive(_ page: Page?, allowed: Bool) -> Payments {
        let items = page?.items ?? []
        let lists = InboxEvidence.splitEvidence(items.filter { !($0.order ?? "").isEmpty || !($0.quote ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty })
        return Payments(allowed: allowed, pending: lists.pending, paid: lists.paid, closed: items.filter(InboxEvidence.closedReport),
                        incomplete: page?.incomplete ?? true, loading: page == nil || page!.loading, unchecked: page?.unchecked,
                        error: page?.error == true, more: page?.before != nil)
    }

    public var lists: EvidenceLists { EvidenceLists(pending: pending, paid: paid) }

    /// The thread strip / Activity: this chat's reports and confirmed orders (none on error or without access).
    public func forThread(id: String, person: String?) -> [PaymentEvidence] {
        allowed && !error ? CustomerJourney.threadEvidence(lists, id: id, person: person) : []
    }

    /// The list may be missing records: still loading, unverified, or older pages unread.
    public var partial: Bool { incomplete || more || loading }

    /// The inbox tabs' counts (customers, not rows); nil while unknown, as on the web.
    public var pendingCount: Int? { error || loading || more || incomplete ? nil : Set(pending.map(\.person)).count }
    public var paidCount: Int? { incomplete || loading ? nil : Set(paid.map(\.person)).count }
}
