import XCTest
@testable import NeemaCore

/// The Sunrise inbox's rules — apps/web/tests/customerFacts.test.mjs and alertTray.test.mjs,
/// plus the queues (Android's SunriseInboxTest).
final class SunriseInboxTests: XCTestCase {
    private func conv(id: String = "c", channel: String = "whatsapp", mode: String = "human", agent: String? = "a",
                      agentName: String? = "Mary Jane", person: String? = nil, stage: String? = nil, waId: String? = nil,
                      unread: Int = 0, followUp: Bool = false) -> Conversation {
        Conversation(id: id, waId: waId, personId: person, interceptMode: mode, leadStage: stage, assignedAgentId: agent,
                     assignedAgentName: agentName, channel: channel, unread: unread, followUpDue: followUp)
    }

    // ── customerFacts.test.mjs ──

    func testOnlyTheSignedInHolderOfAHumanConversationGetsYou() {
        let c = conv()
        XCTAssertEqual(CustomerFacts.handlingLabel(c, agent: "a"), Handling(label: "You", mine: true, assigned: true))
        XCTAssertEqual(CustomerFacts.handlingLabel(c, agent: "b").label, "Mary")
        XCTAssertFalse(CustomerFacts.handlingLabel(c, agent: nil).mine)
        var none = c; none.assignedAgentId = nil
        XCTAssertEqual(CustomerFacts.handlingLabel(none, agent: nil).label, "Unassigned")
        for (mode, label) in [("ai", "Neema"), ("paused", "Paused")] {
            var m = c; m.interceptMode = mode
            let r = CustomerFacts.handlingLabel(m, agent: "a")
            XCTAssertEqual(r.label, label)
            XCTAssertFalse(r.mine)
        }
    }

    func testMissingNumbersAndPlatformIdentifiersNeverBecomePhoneNumbers() {
        let wa = "254700000000"
        XCTAssertEqual(CustomerFacts.chatNumber(channel: "whatsapp", waId: wa), wa)
        for ch in ["facebook", "messenger", "instagram", "tiktok"] { XCTAssertEqual(CustomerFacts.chatNumber(channel: ch, waId: wa), "") }
        for v in [nil, "123", "1234567890123456", "abc12345678"] as [String?] { XCTAssertEqual(CustomerFacts.chatNumber(channel: "whatsapp", waId: v), "") }
    }

    func testLeadStageIsSharedOnlyAcrossUnambiguousLinkedProfilesNeverByName() {
        let row = conv(channel: "messenger", person: "one")
        let linked = conv(id: "l", channel: "whatsapp", person: "one", stage: "qualified")
        let other = conv(id: "o", channel: "whatsapp", person: "two", stage: "lost")
        XCTAssertEqual(CustomerFacts.withLeadStage(row, [linked, other]).leadStage, "qualified")
        XCTAssertNil(CustomerFacts.withLeadStage(row, [other]).leadStage)
        var loose = row; loose.personId = nil
        var looseOther = other; looseOther.personId = nil
        XCTAssertNil(CustomerFacts.withLeadStage(loose, [looseOther]).leadStage)
        var conflict = linked; conflict.leadStage = "won"
        XCTAssertEqual(CustomerFacts.withLeadStage(row, [linked, conflict]).leadStage, "Check stage")
        XCTAssertEqual(CustomerFacts.withLeadStage(linked, [conflict]).leadStage, "qualified")
        XCTAssertNil(row.leadStage)
    }

    func testStageDefaultsToNewAndFlagsOnlyForIsoCodes() {
        XCTAssertEqual(CustomerFacts.stageOf(conv(stage: " ")), "new")
        XCTAssertEqual(CustomerFacts.stageLabel("closed_won"), "Closed won")
        XCTAssertEqual(CustomerFacts.flagOf("ke"), "🇰🇪")
        XCTAssertNil(CustomerFacts.flagOf("Kenya"))
        XCTAssertNil(CustomerFacts.flagOf(nil))
    }

    func testRowsShareALinkedChannelsStage() {
        var a = conv(id: "a", channel: "messenger", mode: "ai", person: "p"); a.lastMessageAt = "2026-12-01T10:00:00Z"
        var b = conv(id: "b", channel: "whatsapp", mode: "ai", person: "p", stage: "proposal"); b.lastMessageAt = "2026-11-01T10:00:00Z"
        var s = InboxUi()
        s.cache = ["a": a, "b": b]
        s.orderKey = Inbox.filterKey(of: InboxQuery())
        s.orderIds = ["a", "b"]
        let rows = Inbox.groupRows(s, me: "me")
        XCTAssertEqual(rows.count, 1)
        XCTAssertEqual(rows.first?.rep.id, "a")
        XCTAssertEqual(rows.first?.sharedStage, "proposal")
    }

    // ── alertTray.test.mjs ──

    func testAlertsKeepAReliableTime() {
        XCTAssertEqual(AlertTray.alertTime("1700000000", now: 1_710_000_000_000), 1_700_000_000_000)
        XCTAssertEqual(AlertTray.alertTime("1700000000123", now: 1_710_000_000_000), 1_700_000_000_123)
        XCTAssertEqual(AlertTray.alertTime("bad", now: 1000), 1000)
        XCTAssertEqual(AlertTray.alertTime(nil, now: 1000), 1000)
        XCTAssertEqual(AlertTray.alertTime("2026-12-13T10:00:00Z", now: 1000), 1000)
        XCTAssertEqual(AlertTray.conversationOf(nil, "first", "x"), "first")
        XCTAssertEqual(AlertTray.conversationOf("", nil, "x"), "x")
    }

    func testTheTrayKeepsTheNewestSixty() {
        var items: [Int] = []
        for i in 0..<65 { items = AlertTray.add(items, i) }
        XCTAssertEqual(items.count, 60)
        XCTAssertEqual(items.first, 64)
        XCTAssertEqual(items.last, 5)
    }

    func testMuteExpiresAndNeverAppliesToIncomingCalls() {
        XCTAssertTrue(AlertTray.silent("transfer", until: -1, now: 0))
        XCTAssertTrue(AlertTray.silent("order", until: 101, now: 100))
        XCTAssertFalse(AlertTray.silent("order", until: 101, now: 101))
        XCTAssertFalse(AlertTray.silent("incoming_call", until: -1, now: 0))
        XCTAssertFalse(AlertTray.silent("order", until: 0, now: 100))
    }

    // ── Avatar.tsx portraits ──

    func testPortraitsMatchTheWebHash() {
        XCTAssertEqual(Portraits.index("abc"), 0)
        XCTAssertEqual(Portraits.index("5f0c1e2a-0000-4d1b-9c3e-123456789abc"), 5)
        XCTAssertEqual(Portraits.index("😀x"), 1)
        XCTAssertEqual(Portraits.index("Grace"), 2)
    }

    // ── Queues and handlers ──

    func testQueuesMapToServerFiltersAndStartClean() {
        let busy = InboxQuery(channel: "instagram", tag: "vip", q: "rose", owner: "yours")
        let repeatQ = Sunrise.chooseQueue(busy, "returning")
        XCTAssertEqual(repeatQ, InboxQuery(tab: "returning"))
        XCTAssertEqual(Sunrise.queueOf(repeatQ), "returning")
        let action = Sunrise.chooseQueue(repeatQ, "attention")
        XCTAssertEqual(action, InboxQuery(queue: "attention"))
        var narrowed = action; narrowed.channel = "whatsapp"
        XCTAssertEqual(Sunrise.chooseQueue(narrowed, "attention"), narrowed)
        var chats = narrowed; chats.queue = "all"
        XCTAssertEqual(Sunrise.chooseQueue(chats, "all"), InboxQuery())
    }

    func testHandlersToggleAndNeemaIsAMode() {
        let ai = Sunrise.chooseHandler(InboxQuery(), "ai")
        XCTAssertEqual(ai.mode, "ai")
        XCTAssertEqual(ai.owner, "all")
        XCTAssertEqual(Sunrise.handlerOf(ai), "ai")
        let me = Sunrise.chooseHandler(ai, "yours")
        XCTAssertEqual(me.mode, "all")
        XCTAssertEqual(me.owner, "yours")
        XCTAssertEqual(Sunrise.chooseHandler(me, "yours"), InboxQuery())
    }

    func testGatedQueuesNeedOrderAccessAndADesk() {
        XCTAssertEqual(Sunrise.visibleQueues(canSeePayments: false, deskAvailable: true).map(\.key), ["all", "attention"])
        XCTAssertEqual(Sunrise.visibleQueues(canSeePayments: true, deskAvailable: false).map(\.key), ["all", "returning", "attention"])
        XCTAssertEqual(Sunrise.visibleQueues(canSeePayments: true, deskAvailable: true).map(\.key), ["all", "returning", "attention", "pending", "paid"])
    }

    func testCountsReadAsTheWebShowsThem() {
        XCTAssertEqual(Sunrise.countLabel(nil), "–")
        XCTAssertEqual(Sunrise.countLabel(0), "0")
        XCTAssertEqual(Sunrise.countLabel(1000), "999+")
        XCTAssertEqual(Sunrise.countLabel(12, more: true), "12+")
        let s = InboxSummary(total: 40, attention: 3)
        XCTAssertEqual(Sunrise.countOf("all", s), 40)
        XCTAssertNil(Sunrise.countOf("returning", s))
        XCTAssertEqual(Sunrise.countOf("attention", s), 3)
    }

    func testSummaryDecodesTheQueueCounts() throws {
        let json = #"{"unread":1,"human":2,"yours":0,"unread_messages":{},"unread_chats":{"all":3,"whatsapp":2},"tags":[],"returning":null,"total":40,"needs":1,"due":2,"attention":3}"#
        let s = try NeemaJSON.decode(InboxSummary.self, from: json)
        XCTAssertEqual(s.total, 40)
        XCTAssertNil(s.returning)
        XCTAssertEqual(s.attention, 3)
        XCTAssertEqual(s.unreadChats?["whatsapp"], 2)
        let c = try NeemaJSON.decode(Conversation.self, from: #"{"id":"x","follow_up_due":true,"customer_state":"comparing"}"#)
        XCTAssertTrue(c.followUpDue)
        XCTAssertEqual(c.customerState, "comparing")
    }

    func testOwnerFiltersMatchTheWeb() {
        let mine = conv(id: "1", agent: "me"), theirs = conv(id: "2", agent: "x"), waiting = conv(id: "3", agent: nil), bot = conv(id: "4", mode: "ai", agent: nil)
        func pick(_ owner: String) -> [String] {
            [mine, theirs, waiting, bot].filter { Sunrise.matches($0, InboxQuery(owner: owner), me: "me", summary: nil) }.map(\.id)
        }
        XCTAssertEqual(pick("yours"), ["1"])
        XCTAssertEqual(pick("team"), ["2"])
        XCTAssertEqual(pick("waiting"), ["3"])
        XCTAssertEqual(pick("human"), ["1", "2", "3"])
        let ai = Sunrise.chooseHandler(InboxQuery(), "ai")
        XCTAssertEqual([mine, bot].filter { Sunrise.matches($0, ai, me: "me", summary: nil) }.map(\.id), ["4"])
    }

    func testActionNeedsAnUnreadRequestForHelpOrADueFollowUp() {
        let f = InboxQuery(queue: "attention")
        let summary = InboxSummary(attention: 2)
        XCTAssertTrue(Sunrise.matches(conv(agent: nil, unread: 2), f, me: "me", summary: summary))
        XCTAssertTrue(Sunrise.matches(conv(agent: "me", unread: 1), f, me: "me", summary: summary))
        XCTAssertFalse(Sunrise.matches(conv(agent: "x", unread: 1), f, me: "me", summary: summary))
        XCTAssertFalse(Sunrise.matches(conv(mode: "ai", unread: 1), f, me: "me", summary: summary))
        XCTAssertTrue(Sunrise.matches(conv(mode: "ai", followUp: true), f, me: "me", summary: summary))
        XCTAssertFalse(Sunrise.matches(conv(agent: nil, unread: 2), f, me: "me", summary: InboxSummary()))
    }

    func testFilterKeysTellQueuesAndOwnersApart() {
        XCTAssertNotEqual(Inbox.filterKey(of: InboxQuery()), Inbox.filterKey(of: InboxQuery(queue: "attention")))
        XCTAssertNotEqual(Inbox.filterKey(of: InboxQuery()), Inbox.filterKey(of: InboxQuery(owner: "team")))
    }
}
