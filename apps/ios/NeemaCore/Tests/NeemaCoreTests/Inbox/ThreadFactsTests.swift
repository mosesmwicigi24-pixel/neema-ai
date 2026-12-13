import XCTest
@testable import NeemaCore

/// The chat header's facts (apps/web/tests/customerFacts.test.mjs) and the thread's private-reply receipts.
final class ThreadFactsTests: XCTestCase {
    private func conv(_ mode: String, _ agentId: String? = nil, _ agentName: String? = nil) -> Conversation {
        Conversation(id: "c", interceptMode: mode, assignedAgentId: agentId, assignedAgentName: agentName)
    }

    func testOnlyTheSignedInHolderOfAHumanConversationGetsYou() {
        let c = conv("human", "a", "Mary Jane")
        XCTAssertEqual(ThreadFacts.handling(c, agent: "a"), Handling(label: "You", mine: true, assigned: true))
        XCTAssertEqual(ThreadFacts.handling(c, agent: "b").label, "Mary")
        XCTAssertFalse(ThreadFacts.handling(c, agent: nil).mine)
        var none = c; none.assignedAgentId = nil
        XCTAssertEqual(ThreadFacts.handling(none, agent: nil).label, "Unassigned")
        for (mode, label) in [("ai", "Neema"), ("paused", "Paused")] {
            var m = c; m.interceptMode = mode
            let r = ThreadFacts.handling(m, agent: "a")
            XCTAssertEqual(r.label, label)
            XCTAssertFalse(r.mine)
        }
    }

    func testMissingNumbersAndPlatformIdentifiersNeverBecomePhoneNumbers() {
        let wa = "254700000000"
        XCTAssertEqual(ThreadFacts.chatNumber(channel: "whatsapp", waId: wa), wa)
        for ch in ["facebook", "messenger", "instagram", "tiktok"] { XCTAssertEqual(ThreadFacts.chatNumber(channel: ch, waId: wa), "") }
        for v in [nil, "123", "1234567890123456", "abc12345678"] as [String?] { XCTAssertEqual(ThreadFacts.chatNumber(channel: "whatsapp", waId: v), "") }
    }

    func testLeadStageIsSharedOnlyAcrossUnambiguousLinkedProfiles() {
        var row = Conversation(id: "1", personId: "one"); row.name = "Grace"; row.channel = "messenger"
        var linked = row; linked.channel = "whatsapp"; linked.leadStage = "qualified"
        var other = linked; other.personId = "two"; other.leadStage = "lost"
        XCTAssertEqual(ThreadFacts.withLeadStage(row, rows: [linked, other]).leadStage, "qualified")
        var won = linked; won.leadStage = "won"
        XCTAssertEqual(ThreadFacts.withLeadStage(row, rows: [linked, won]).leadStage, "Check stage")
        var unlinked = row; unlinked.personId = nil
        XCTAssertNil(ThreadFacts.withLeadStage(unlinked, rows: [linked]).leadStage)
        XCTAssertEqual(ThreadFacts.stage(row), "new")
        XCTAssertEqual(ThreadFacts.stageLabel("Check stage"), "Check Stage")
    }

    func testCountryFlagAndName() {
        XCTAssertEqual(ThreadFacts.flag("ke"), "🇰🇪")
        XCTAssertNil(ThreadFacts.flag("KEN"))
        XCTAssertNotNil(ThreadFacts.country(iso: "KE", fallback: "Kenya"))
        XCTAssertEqual(ThreadFacts.country(iso: nil, fallback: " Somewhere "), "Somewhere")
        XCTAssertTrue(ThreadFacts.phoneIsName("+254 700 000000", phone: "+254 700 000000"))
        XCTAssertFalse(ThreadFacts.phoneIsName("Grace", phone: "+254 700 000000"))
    }

    func testTheGlanceShowsOnlyRealMoney() {
        let g = CustomerGlance(raw: JSONValue.parse(#"{"lead_score":72,"collected":[{"currency":"KES","amount":12000,"orders":2},{"currency":"kes","amount":5,"orders":1},{"currency":"USD","amount":0,"orders":1},{"currency":"USD","amount":"9","orders":1}]}"#))!
        XCTAssertEqual(g.leadScore, 72)
        XCTAssertEqual(ThreadFacts.money(g).map(\.currency), ["KES"])
        XCTAssertEqual(ThreadFacts.amount(12000), "12,000")
        XCTAssertEqual(ThreadFacts.amount(1250.5), "1,250.5")
        XCTAssertNil(CustomerGlance(raw: JSONValue.parse("null")))
    }

    func testAPrivateReplyShowsOnceUnderThePublicReplyWhenLoaded() throws {
        let pr = #""private_reply":{"comment_id":"cm1","text":"Hi","status":"accepted","translation":null,"messenger_conversation_id":"conv-2","thread_url":"https://business.facebook.com/x","page_inbox_url":"javascript:x"}"#
        let comment = try NeemaJSON.decode(ThreadMsg.self, from: #"{"id":"a","direction":"inbound",\#(pr)}"#)
        let reply = try NeemaJSON.decode(ThreadMsg.self, from: #"{"id":"b","direction":"outbound",\#(pr)}"#)
        XCTAssertEqual(comment.privateReply?.statusLabel, "Accepted by Messenger")
        XCTAssertNil(comment.privateReply?.pageInboxUrl) // only web links leave the app
        XCTAssertEqual(ThreadFacts.privateReplyAnchors([comment]), ["cm1": "a"])
        XCTAssertEqual(ThreadFacts.privateReplyAnchors([comment, reply]), ["cm1": "b"])
        XCTAssertEqual(PrivateReply(raw: JSONValue.parse(#"{"comment_id":"x","status":"odd"}"#))?.statusLabel, "Send unconfirmed")
    }

    func testAFreshPostPicture() {
        XCTAssertEqual(PostMedia(raw: JSONValue.parse(#"{"thumb":"https://cdn/x.jpg","media_type":"","has_video":true,"permalink":"https://fb/p"}"#))?.hasVideo, true)
        XCTAssertNil(PostMedia(raw: JSONValue.parse(#"{"thumb":""}"#)))
    }
}
