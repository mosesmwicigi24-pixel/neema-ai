import XCTest
@testable import NeemaCore

/// Mirrors apps/web/tests/customerJourney.test.mjs case for case (Android: CustomerJourneyTest).
final class CustomerJourneyTests: XCTestCase {
    let at = "2026-12-08T10:00:00+03:00"
    lazy var claim = PaymentEvidence(person: "customer", conversationId: "chat", at: at, reference: "BH-21")
    let paid = PaymentEvidence(person: "customer", conversationId: "chat", at: "2026-12-08T07:01:00Z", order: "BH-21")

    private func with(_ r: PaymentEvidence, _ f: (inout PaymentEvidence) -> Void) -> PaymentEvidence { var c = r; f(&c); return c }
    private func ev(_ id: String, _ kind: String = "", at: String?? = .none, label: String = "", _ f: (inout ActivityEvent) -> Void = { _ in }) -> ActivityEvent {
        var e = ActivityEvent(id: id, kind: kind, label: label, at: at ?? self.at)
        f(&e)
        return e
    }

    func testTheThreadRequiresBothTheSamePersonAndTheSameChat() {
        let rows = InboxEvidence.splitEvidence([claim, with(paid) { $0.person = "other" }, with(claim) { $0.conversationId = "sibling" }])
        XCTAssertEqual(CustomerJourney.threadEvidence(rows, id: "chat", person: "customer"), [claim])
        XCTAssertEqual(CustomerJourney.threadEvidence(rows, id: "other", person: "customer"), [])
        XCTAssertEqual(CustomerJourney.threadEvidence(rows, id: "chat", person: nil), [])
    }

    func testAConversationWithNoLinkedPersonUsesOnlyItsOwnFallbackKey() {
        let local = with(claim) { $0.person = "chat" }
        let rows = InboxEvidence.splitEvidence([claim, local, with(local) { $0.conversationId = "other" }])
        XCTAssertEqual(CustomerJourney.threadEvidence(rows, id: "chat"), [local])
    }

    func testALaterReportLeadsEvenIfAnotherOrderHasBeenApproved() {
        let later = with(claim) { $0.at = "2026-12-08T07:10:00Z" }
        let unrelated = with(paid) { $0.order = "BH-22"; $0.at = "2026-12-08T07:20:00Z" }
        let rows = InboxEvidence.splitEvidence([claim, paid, later, unrelated])
        XCTAssertEqual(CustomerJourney.threadEvidence(rows, id: "chat", person: "customer"), [later, unrelated, paid])
        XCTAssertEqual(rows.paid, [paid, unrelated])
    }

    func testAMatchingApprovalClearsThatClaimAndLeavesUnmatchedReportsInView() {
        let other = with(claim) { $0.reference = nil }
        XCTAssertEqual(CustomerJourney.threadEvidence(InboxEvidence.splitEvidence([claim, paid]), id: "chat", person: "customer"), [paid])
        XCTAssertEqual(CustomerJourney.threadEvidence(InboxEvidence.splitEvidence([claim, other, paid]), id: "chat", person: "customer"), [other, paid])
    }

    func testTimelineSortsAbsoluteTimesKeepsSourceIdentitiesAndHandlesUnknownDates() {
        let rows = CustomerJourney.entries([
            ev("1", at: "2026-12-08T06:55:00Z") { $0.sourceConversationId = "sibling" },
            ev("missing", at: .some(nil)), ev("bad", at: "invalid"),
        ], [paid])
        XCTAssertEqual(rows.map(\.key), ["a:missing", "a:bad", "a:1", "p:0"])
        XCTAssertEqual(rows[2].event?.sourceConversationId, "sibling")
    }

    func testActivityKeepsDecisionsAndSkipsChatFlagsAndTechnicalSteps() {
        let rows = CustomerJourney.entries([
            ev("decision", "tool") { $0.level = "customer"; $0.actor = "neema" },
            ev("flag1", "flag"), ev("steps", "tool") { $0.level = "technical"; $0.count = 3 },
        ], [])
        XCTAssertEqual(rows.map(\.key), ["a:decision"])
        XCTAssertEqual(rows[0].event?.actor, "neema")
    }

    func testRestrictedActivityKeepsOnlySafeEventsEvenWithAStalePrivilegedResponse() {
        let events = ["order", "tool", "future_kind", "stage"].map { kind in
            ev(kind, kind, label: "USD 4321") { $0.detail = "USD 4321"; $0.sourceConversationId = "other" }
        }
        let rows = CustomerJourney.entries(events, [with(paid) { $0.amount = "4321" }], ordersAllowed: false)
        XCTAssertEqual(rows.map(\.key), ["a:stage"])
        XCTAssertEqual(rows[0].event?.label, "Lead stage updated")
        XCTAssertNil(rows[0].event?.sourceConversationId)
        XCTAssertFalse(String(describing: rows).contains("4321"))
        XCTAssertTrue(String(describing: CustomerJourney.entries(events, [paid], ordersAllowed: true)).contains("4321"))
    }

    func testOnlyTheLinkedReporterCanSeeTheOrderInAnotherThreadOfTheSamePerson() {
        let row = PaymentEvidence(reports: [PaymentReport(conversationId: "reporter")], person: "a", conversationId: "buyer", order: "BH-42")
        let lists = InboxEvidence.splitEvidence([row])
        XCTAssertEqual(CustomerJourney.threadEvidence(lists, id: "reporter", person: "a"), [row])
        XCTAssertEqual(CustomerJourney.threadEvidence(lists, id: "other", person: "a"), [])
        XCTAssertEqual(CustomerJourney.threadEvidence(lists, id: "reporter", person: "b"), [])
    }

    func testAnEnquiryStaysVisibleToRestrictedStaffWithoutRevealingItsHubCustomerLink() {
        let enquiry = ev("enquiry", "website_handoff", label: "Website enquiry linked") { $0.detail = "ENQ-0123456789ABCDEF"; $0.hubCustomerId = 177 }
        let restricted = CustomerJourney.entries([enquiry], [], ordersAllowed: false)[0].event!
        let allowed = CustomerJourney.entries([enquiry], [], ordersAllowed: true)[0].event!
        XCTAssertEqual(restricted.detail, enquiry.detail)
        XCTAssertNil(restricted.hubCustomerId)
        XCTAssertEqual(allowed.hubCustomerId, 177)
    }

    func testARestrictedEnquiryKeepsOnlyAWellFormedReferenceAndChat() {
        let enquiry = ev("e", "website_handoff", label: "x") { $0.detail = "call 0712345678"; $0.sourceConversationId = "not-a-uuid" }
        let shown = CustomerJourney.entries([enquiry], [], ordersAllowed: false)[0].event!
        XCTAssertNil(shown.detail)
        XCTAssertNil(shown.sourceConversationId)
        let uuid = "0f8fad5b-d9cb-469f-a165-70867728950e"
        var linked = enquiry; linked.sourceConversationId = uuid
        XCTAssertEqual(CustomerJourney.entries([linked], [], ordersAllowed: false)[0].event?.sourceConversationId, uuid)
    }

    func testAHubOrderOfTheVerifiedCustomerIsItsOwnEntryBesideTheEnquiry() {
        let enquiry = ev("web-handoff-1", "website_handoff", at: "2026-12-10T08:00:00+00:00", label: "Website enquiry linked") {
            $0.detail = "ENQ-76EE9851E37E438D"; $0.hubCustomerId = 177
        }
        let order = ev("hub-ord-692", "order", at: "2026-12-11T09:30:00+00:00", label: "Order completed · paid") {
            $0.detail = "1 item — KES 4,500"; $0.hubOrderId = 692; $0.hubOrderNumber = "BH-1VXJ7IID"
        }
        let rows = CustomerJourney.entries([order, enquiry], [])
        XCTAssertEqual(rows.map(\.key), ["a:web-handoff-1", "a:hub-ord-692"])
        XCTAssertEqual(rows[1].event?.hubOrderId, 692)
        XCTAssertEqual(InboxEvidence.hubRecordHref(.order, rows[1].event?.hubOrderId), "https://hub.bethanyhouse.co.ke/handoff/orders/692")
        XCTAssertNil(rows[0].event?.hubOrderId)
        // without order access the order entry, its number and its amount are gone
        let hidden = CustomerJourney.entries([order, enquiry], [], ordersAllowed: false)
        XCTAssertEqual(hidden.map(\.key), ["a:web-handoff-1"])
        let text = String(describing: hidden)
        for secret in ["692", "BH-1VXJ7IID", "4,500", "177"] { XCTAssertFalse(text.contains(secret), secret) }
    }

    func testTheLedgerDecodesTheServersShape() throws {
        let r = try NeemaJSON.decode(ActivityResponse.self, from: #"{"orders_visible":true,"events":[{"id":"hub-ord-1","kind":"order","label":"Order","at":null,"hub_order_id":692,"hub_order_number":"BH-1","hub_customer_id":"177","actor":"neema","level":"customer","count":2,"source_conversation_id":"s"}]}"#)
        XCTAssertEqual(r.ordersVisible, true)
        let e = r.events[0]
        XCTAssertEqual(e.hubOrderId, 692)
        XCTAssertNil(e.hubCustomerId)
        XCTAssertEqual(e.hubOrderNumber, "BH-1")
        XCTAssertEqual(e.count, 2)
        XCTAssertEqual(e.sourceConversationId, "s")
        XCTAssertNil(try NeemaJSON.decode(ActivityResponse.self, from: #"{"events":[]}"#).ordersVisible)
    }
}
