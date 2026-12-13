import XCTest
@testable import NeemaCore

/// Mirrors apps/web/tests/inboxEvidence.test.mjs case for case (Android: InboxEvidenceTest).
final class InboxEvidenceTests: XCTestCase {
    let base = "https://hub.bethanyhouse.co.ke"
    let claim = PaymentEvidence(person: "one", at: "2026-12-08T08:00:00Z", reference: "BH-42")
    let paid = PaymentEvidence(person: "one", at: "2026-12-08T09:00:00Z", order: "BH-42")

    private func with(_ r: PaymentEvidence, _ f: (inout PaymentEvidence) -> Void) -> PaymentEvidence { var c = r; f(&c); return c }

    func testOnlyASubsequentStaffConfirmationOfTheMatchingOrderClearsAClaim() {
        XCTAssertEqual(InboxEvidence.splitEvidence([claim, paid]), EvidenceLists(pending: [], paid: [paid]))
        for other in [with(paid) { $0.person = "two" }, with(paid) { $0.order = "BH-420" }, with(paid) { $0.at = "2026-12-08T07:59:00Z" }] {
            XCTAssertEqual(InboxEvidence.splitEvidence([claim, other]).pending, [claim])
        }
    }

    func testTheSamePersonCanHaveAPaidOrderAndAnUnmatchedClaim() {
        let unmatched = with(claim) { $0.reference = nil }
        let other = with(claim) { $0.reference = "BH-41" }
        XCTAssertEqual(InboxEvidence.splitEvidence([unmatched, claim, paid, other]), EvidenceLists(pending: [unmatched, other], paid: [paid]))
    }

    func testVerifiedOffPageOrdersRetainTheirReportLinksWhenHistoryLoads() {
        let first = with(paid) { $0.hubId = 42; $0.reports = [PaymentReport(claimId: "one")] }
        XCTAssertEqual(InboxEvidence.splitEvidence([first, with(paid) { $0.hubId = 42 }]), EvidenceLists(pending: [], paid: [first]))
    }

    func testNeverInferStaffConfirmationForOfflineOrPartialClaimsFromAnOlderPage() {
        for state in ["partial", "unavailable"] {
            let row = with(claim) { $0.claimId = "one"; $0.reviewState = state }
            XCTAssertEqual(InboxEvidence.splitEvidence([row, paid]).pending, [row])
        }
        for state in ["cancelled", "refunded"] {
            XCTAssertEqual(InboxEvidence.splitEvidence([with(claim) { $0.reviewState = state }]), EvidenceLists(pending: [], paid: []))
        }
    }

    func testStaffSeeIndependentPaymentAndFulfilmentStates() {
        XCTAssertEqual(InboxEvidence.hubStatus(with(paid) { $0.fulfillment = "Processing" }), "Fully paid")
        XCTAssertEqual(InboxEvidence.hubStatus(with(claim) { $0.fulfillment = "Shipped" }), "Awaiting confirmation")
        XCTAssertEqual(InboxEvidence.hubStatus(with(claim) { $0.reference = nil }), "Order not linked")
        let labels = ["partial": "Part paid", "refunded": "Refunded", "cancelled": "Cancelled", "unavailable": "Check unavailable", "awaiting": "Awaiting confirmation"]
        for (state, label) in labels {
            XCTAssertEqual(InboxEvidence.hubStatus(with(paid) { $0.reviewState = state }), label)
            XCTAssertEqual(InboxEvidence.dispatchPriority(with(paid) { $0.reviewState = state }), 2)
        }
        let order = ["Dispatched", "Ready", "Shipped", "Processing", "Delivered", "Completed"]
            .map { f in with(paid) { $0.fulfillment = f } }
        let sorted = Array(order.enumerated()).sorted { a, b in
            let d = InboxEvidence.dispatchPriority(a.element) - InboxEvidence.dispatchPriority(b.element)
            return d != 0 ? d < 0 : a.offset < b.offset
        }.map { $0.element.fulfillment }
        XCTAssertEqual(sorted, ["Ready", "Processing", "Dispatched", "Shipped", "Delivered", "Completed"])
    }

    func testATillReceiptOpensItsExactStaffOrderRegardlessOfBasketSize() {
        for n in [0, 1, 20, 45] {
            let sale = with(paid) { $0.order = "POS-261208-A9"; $0.hubId = 731; $0.products = Array(repeating: "3 × Tray", count: n) }
            XCTAssertEqual(InboxEvidence.hubReceiptHref(sale), base + "/handoff/orders/731")
            XCTAssertEqual(InboxEvidence.hubReceiptHref(with(sale) { $0.hubId = 732 }), base + "/handoff/orders/732")
        }
    }

    /// The web's invalid ids arrive as JSON here: each decodes to no id, so no link.
    private func decoded(_ hubId: String) -> PaymentEvidence {
        try! NeemaJSON.decode(PaymentEvidence.self, from: #"{"person":"one","order":"BH-42","at":"2026-12-08T09:00:00Z","hub_id":"# + hubId + "}")
    }

    func testAReportOrAnInvalidHubIdNeverGeneratesAReceiptLink() {
        for hubId in ["null", "0", "-1", "1.2", #""12/other""#, #""177""#, "9007199254740992"] {
            XCTAssertNil(InboxEvidence.hubReceiptHref(decoded(hubId)), hubId)
        }
        XCTAssertEqual(decoded("42").hubId, 42)
        XCTAssertNil(InboxEvidence.hubReceiptHref(paid))
        XCTAssertNil(InboxEvidence.hubReceiptHref(with(claim) { $0.hubId = 42 }))
        XCTAssertNil(InboxEvidence.hubReceiptHref(with(paid) { $0.order = " "; $0.hubId = 42 }))
        for state in ["partial", "awaiting", "unavailable", "cancelled", "refunded"] {
            XCTAssertNil(InboxEvidence.hubReceiptHref(with(paid) { $0.hubId = 42; $0.reviewState = state }))
        }
    }

    func testVerifiedPendingOrdersOpenInHubWithoutImplyingAReceipt() {
        for state in ["awaiting", "partial", "cancelled", "refunded"] {
            let row = with(claim) { $0.hubId = 42; $0.reviewState = state }
            XCTAssertEqual(InboxEvidence.hubOrderHref(row), InboxEvidence.hubReceiptHref(with(paid) { $0.hubId = 42 }))
            XCTAssertNil(InboxEvidence.hubReceiptHref(row))
        }
        for row in [with(claim) { $0.hubId = 42 }, with(claim) { $0.hubId = 42; $0.reviewState = "unavailable" },
                    with(claim) { $0.reviewState = "partial" }, PaymentEvidence(hubId: 42, reviewState: "awaiting")] {
            XCTAssertNil(InboxEvidence.hubOrderHref(row))
        }
    }

    func testActivityLinksGoOnlyToTheExactKnownHubRecord() {
        XCTAssertEqual(InboxEvidence.hubRecordHref(.customer, 177), base + "/admin/sales/customers/177")
        XCTAssertEqual(InboxEvidence.hubRecordHref(.order, 731), base + "/handoff/orders/731")
        for invalid in [nil, -1, 0, 9_007_199_254_740_992] as [Int64?] {
            XCTAssertNil(InboxEvidence.hubRecordHref(.customer, invalid))
            XCTAssertNil(InboxEvidence.hubRecordHref(.order, invalid))
        }
    }

    // ── Beyond the web tests: the desk's formatting, search and sort ──

    func testAmountsGroupTheHubsExactDecimalWithoutAFloat() {
        XCTAssertEqual(InboxEvidence.amount("KES", "4500.00"), "KES 4,500")
        XCTAssertEqual(InboxEvidence.amount("USD", "1234567.5"), "USD 1,234,567.5")
        XCTAssertEqual(InboxEvidence.amount("KES", "12345678901234567.89"), "KES 12,345,678,901,234,567.89")
        XCTAssertEqual(InboxEvidence.amount("KES", "450"), "KES 450")
        XCTAssertEqual(InboxEvidence.amount(nil, "1"), "Amount unavailable")
        XCTAssertEqual(InboxEvidence.amount("KES", nil), "Amount unavailable")
    }

    func testSearchReadsNamesOrdersQuotesAndTheHubStatus() {
        let row = with(claim) { $0.name = "Mary"; $0.quote = "I have paid"; $0.channel = "whatsapp"; $0.reports = [PaymentReport(claimId: "c", quote: "sent via mpesa")] }
        XCTAssertTrue(InboxEvidence.matches(row, term: "mary"))
        XCTAssertTrue(InboxEvidence.matches(row, term: "MPESA"))
        XCTAssertTrue(InboxEvidence.matches(row, term: "awaiting"))
        XCTAssertTrue(InboxEvidence.matches(row, term: ""))
        XCTAssertFalse(InboxEvidence.matches(row, term: "zzz"))
        XCTAssertFalse(InboxEvidence.matches(row, term: "", channel: "messenger"))
    }

    func testSortingFollowsTheDesksCycle() {
        let a = with(paid) { $0.fulfillment = "Shipped"; $0.at = "2026-12-08T10:00:00Z" }
        let b = with(paid) { $0.fulfillment = "Ready"; $0.at = "2026-12-08T08:00:00Z" }
        let c = with(paid) { $0.fulfillment = "Processing"; $0.at = "2026-12-08T09:00:00Z" }
        XCTAssertEqual(InboxEvidence.sort([a, b, c], .dispatch), [b, c, a])
        XCTAssertEqual(InboxEvidence.sort([a, b, c], .newest), [a, c, b])
        XCTAssertEqual(InboxEvidence.sort([a, b, c], .oldest), [b, c, a])
        XCTAssertEqual(PaymentSort.oldest.next(paid: true), .dispatch)
        XCTAssertEqual(PaymentSort.oldest.next(paid: false), .newest)
    }

    func testAPageDecodesTheServersShape() throws {
        let page = try NeemaJSON.decode(PaymentReviewPage.self, from: #"{"items":[{"person":"p","conversation_id":"c","channel":"whatsapp","at":"2026-12-08T08:00:00Z","claim_id":"x","review_state":"partial","confirmed_amount":"100.00","balance":"50.00","reports":[{"claim_id":"x","conversation_id":"c","at":"2026-12-08T08:00:00Z","quote":"paid"}]}],"incomplete":true,"unchecked":3,"before":991}"#)
        XCTAssertEqual(page.items.count, 1)
        XCTAssertEqual(InboxEvidence.hubStatus(page.items[0]), "Part paid")
        XCTAssertEqual(page.items[0].reports?.first?.quote, "paid")
        XCTAssertEqual(page.unchecked, 3)
        XCTAssertEqual(page.before, 991)
        XCTAssertTrue(page.incomplete)
    }
}

/// `usePayments`' derived lists (Android `Payments`).
final class PaymentsStateTests: XCTestCase {
    func testOnlyRowsWithAnOrderOrTheCustomersWordsCountAndClosedReportsStandApart() {
        let page = Payments.Page(agent: "me", items: [
            PaymentEvidence(person: "a", conversationId: "c1", at: "2026-12-08T08:00:00Z", quote: "paid", reference: "BH-1"),
            PaymentEvidence(person: "b", conversationId: "c2", at: "2026-12-08T08:00:00Z", quote: "  "),
            PaymentEvidence(person: "c", conversationId: "c3", at: "2026-12-08T09:00:00Z", order: "BH-9"),
            PaymentEvidence(claimId: "x", reviewState: "refunded", person: "d", conversationId: "c4", at: "2026-12-08T08:00:00Z", quote: "sent", reference: "BH-4"),
        ], incomplete: false, unchecked: nil, before: nil)
        let p = Payments.derive(page, allowed: true)
        XCTAssertEqual(p.pending.map(\.person), ["a"])
        XCTAssertEqual(p.paid.map(\.person), ["c"])
        XCTAssertEqual(p.closed.map(\.person), ["d"])
        XCTAssertEqual(p.pendingCount, 1)
        XCTAssertEqual(p.paidCount, 1)
        XCTAssertFalse(p.partial)
        XCTAssertEqual(p.forThread(id: "c1", person: "a").count, 1)
        XCTAssertTrue(Payments.derive(page, allowed: false).forThread(id: "c1", person: "a").isEmpty)
    }

    func testUnknownCountsWhileLoadingIncompleteOrFailed() {
        let none = Payments.derive(nil, allowed: true)
        XCTAssertTrue(none.loading)
        XCTAssertNil(none.pendingCount)
        XCTAssertNil(none.paidCount)
        let failed = Payments.derive(.failed(agent: "me"), allowed: true)
        XCTAssertTrue(failed.error)
        XCTAssertTrue(failed.forThread(id: "c1", person: nil).isEmpty)
        let more = Payments.derive(Payments.Page(agent: "me", items: [], incomplete: false, unchecked: nil, before: 99), allowed: true)
        XCTAssertNil(more.pendingCount)
        XCTAssertEqual(more.paidCount, 0)
        XCTAssertTrue(more.partial)
    }

    func testAnOlderPageAppendsAndKeepsAnEarlierIncompleteMark() {
        let first = Payments.Page(agent: "me", items: [PaymentEvidence(person: "a")], incomplete: true, unchecked: 2, before: 10)
        let next = Payments.Page.merged(agent: "me", previous: first, got: PaymentReviewPage(items: [PaymentEvidence(person: "b")], incomplete: false, unchecked: 0, before: nil))
        XCTAssertEqual(next.items.map(\.person), ["a", "b"])
        XCTAssertTrue(next.incomplete)
        XCTAssertNil(next.before)
        XCTAssertEqual(next.unchecked, 0)
    }
}
