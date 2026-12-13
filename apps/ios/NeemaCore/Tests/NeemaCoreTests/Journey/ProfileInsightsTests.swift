import XCTest
@testable import NeemaCore

/// CustomerSidebar.tsx's Insights figures (#407) and order visibility (#441) — Android ProfileInsightsTest.
final class ProfileInsightsTests: XCTestCase {
    private func profile(_ json: String) -> CustomerProfile { try! NeemaJSON.decode(CustomerProfile.self, from: json) }

    func testOrdersShowOnlyWithAccessAndWhenTheServerAllows() {
        let p = profile(#"{"id":"u"}"#)
        XCTAssertTrue(ProfileInsights.showOrders(canSeeOrders: true, profile: p))
        XCTAssertFalse(ProfileInsights.showOrders(canSeeOrders: false, profile: p))
        XCTAssertFalse(ProfileInsights.showOrders(canSeeOrders: true, profile: profile(#"{"id":"u","orders_visible":false}"#)))
        XCTAssertTrue(ProfileInsights.showOrders(canSeeOrders: true, profile: profile(#"{"id":"u","orders_visible":true}"#)))
    }

    func testAViewerWithoutOrderAccessGetsNoOrdersInThePanel() {
        let p = profile(#"{"id":"u","orders":[{"id":"o1","total":500,"items":[]}],"total_spent":500}"#)
        XCTAssertEqual(PanelCtx.make(profile: p, allOrders: [], waId: nil, customStages: [], isAdmin: false).orders.count, 1)
        let hidden = PanelCtx.make(profile: p, allOrders: [], waId: nil, customStages: [], isAdmin: false, canSeeOrders: false)
        XCTAssertTrue(hidden.orders.isEmpty)
        XCTAssertFalse(hidden.showOrders)
    }

    func testCollectedAndOpenMoneyStayPerCurrency() {
        let p = profile(#"{"id":"u","orders_listed":5,"purchase_history":{"status":"ok","source":"hub","collected":[{"currency":"KES","amount":12500,"orders":2},{"currency":"USD","amount":"40.50","orders":1}],"open":[{"currency":"KES","amount":3000,"orders":1,"balance_unknown_orders":1,"balance_unknown_order_total":4500}],"cancelled_orders":2}}"#)
        let rows = Dictionary(uniqueKeysWithValues: ProfileInsights.purchaseSummaryRows(p, orderCount: 3, totalSpent: 0, lastOrderAt: nil).map { ($0.label, $0.value) })
        XCTAssertEqual(rows["Collected (paid, of 5 listed)"], "KES 12,500 · 2\nUSD 40.5 · 1")
        XCTAssertEqual(rows["Open balance (unpaid)"], "KES 3,000 · 1 + 1 part-paid, balance not known (order total KES 4,500)")
        XCTAssertEqual(rows["Cancelled (not counted)"], "2")
        XCTAssertFalse(rows.keys.contains { $0.hasPrefix("Paid (") })
    }

    func testAnOpenLineWithOnlyUnknownBalancesNamesThemAlone() {
        let p = profile(#"{"id":"u","purchase_history":{"status":"ok","collected":[],"open":[{"currency":"KES","amount":0,"orders":0,"balance_unknown_orders":2,"balance_unknown_order_total":9000}]}}"#)
        let rows = Dictionary(uniqueKeysWithValues: ProfileInsights.purchaseSummaryRows(p, orderCount: 0, totalSpent: 0, lastOrderAt: nil).map { ($0.label, $0.value) })
        XCTAssertEqual(rows["Collected (paid, of 0 listed)"], "—")
        XCTAssertEqual(rows["Open balance (unpaid)"], "2 part-paid, balance not known (order total KES 9,000)")
        XCTAssertNil(rows["Cancelled (not counted)"])
    }

    func testWithoutTheShopsHistoryThePaidUnpaidSplitRemains() {
        let p = profile(#"{"id":"u","paid_orders":2,"paid_spent":5000,"unpaid_orders":1,"unpaid_spent":700,"orders_listed":3}"#)
        let rows = Dictionary(uniqueKeysWithValues: ProfileInsights.purchaseSummaryRows(p, orderCount: 3, totalSpent: 5700, lastOrderAt: nil).map { ($0.label, $0.value) })
        XCTAssertEqual(rows["Paid (of 3 listed)"], "2 · KES 5,000")
        XCTAssertEqual(rows["Unpaid / open"], "1 · KES 700")
        XCTAssertEqual(rows["Avg order value"], "KES 1,900")
    }

    func testNoticesSayHowSureTheHistoryIs() {
        XCTAssertTrue(ProfileInsights.purchaseNotices(nil).isEmpty)
        let n = ProfileInsights.purchaseNotices(PurchaseHistory(status: "unavailable", partial: true, unverifiedNumbers: 1))
        XCTAssertEqual(n.count, 3)
        XCTAssertTrue(n[0].text.hasPrefix("The shop's purchase history could not be read"))
        XCTAssertTrue(n.allSatisfy { $0.warning })
        let none = ProfileInsights.purchaseNotices(PurchaseHistory(status: "none"))
        XCTAssertEqual(none.map { $0.text }, ["No purchases on the shop's record under this customer's number."])
        XCTAssertEqual(none.map { $0.warning }, [false])
    }
}

/// #441: a viewer without order access gets leads without `total_spent`, and no money is shown.
final class LeadsOrderVisibilityTests: XCTestCase {
    private func decode(_ s: String) -> [Lead] { try! NeemaJSON.decode([Lead].self, from: s) }

    func testLeadsWithoutTotalSpentHideThePipelineMoney() {
        let leads = decode(#"[{"id":"a","lead_stage":"won","total_orders":2},{"id":"b","lead_stage":"new"}]"#)
        XCTAssertTrue(leads.allSatisfy { $0.totalSpent == nil })
        let board = LeadsRules.buildBoard(leads, filtered: leads, stages: [])
        XCTAssertFalse(board.moneyVisible)
        XCTAssertEqual(board.wonValue, 0)
    }

    func testOneLeadWithoutMoneyHidesTheTotalsAndAnEmptyBoardShowsNone() {
        let mixed = decode(#"[{"id":"a","lead_stage":"won","total_spent":500},{"id":"b","lead_stage":"new"}]"#)
        XCTAssertFalse(LeadsRules.buildBoard(mixed, filtered: mixed, stages: []).moneyVisible)
        XCTAssertFalse(LeadsRules.buildBoard([], filtered: [], stages: []).moneyVisible)
        let all = decode(#"[{"id":"a","lead_stage":"won","total_spent":500},{"id":"b","lead_stage":"new","total_spent":0}]"#)
        let board = LeadsRules.buildBoard(all, filtered: all, stages: [])
        XCTAssertTrue(board.moneyVisible)
        XCTAssertEqual(board.wonValue, 500)
    }
}
