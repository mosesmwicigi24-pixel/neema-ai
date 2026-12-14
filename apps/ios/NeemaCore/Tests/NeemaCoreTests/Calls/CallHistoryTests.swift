import Foundation
import XCTest
@testable import NeemaCore

/// apps/web/tests/callHistory.test.mjs: relating a missed call to the attempt
/// that returned it, and the history's rows, days and timeline.
/// Android `calls/CallHistoryTest.kt`.
final class CallHistoryTests: XCTestCase {
    private func row(_ id: String, _ minute: String, _ f: (inout Call) -> Void = { _ in }) -> Call {
        var c = Call(id: id, callId: id, waId: "254700000000", channel: "whatsapp", direction: "inbound",
                     status: "missed", startedAt: "2026-12-12T09:\(minute):00Z")
        f(&c)
        return c
    }

    func testAnUnansweredAttemptKeepsTheOriginalOpenAndUsesTheNewestOutcome() {
        let original = row("missed", "10") { $0.followUpOpen = true }
        let first = row("first", "15") { $0.direction = "outbound"; $0.status = "no_answer" }
        let second = row("second", "20") { $0.direction = "outbound"; $0.status = "no_answer" }
        let callbacks = callBackHistory([second, first, original])
        XCTAssertEqual(callbacks["missed"], CallBack(original: original, attempt: second, answered: false))
        XCTAssertNil(callbacks["second"])
    }

    func testAConnectedOutboundAttemptIsACallbackAfterTheServerClosesTheFollowUp() {
        let original = row("missed", "10")
        let returned = row("returned", "11") { $0.direction = "outbound"; $0.status = "completed"; $0.duration = 45 }
        let callbacks = callBackHistory([returned, original])
        XCTAssertEqual(callbacks["returned"], CallBack(original: original, attempt: returned, answered: true))
        XCTAssertEqual(callbacks["missed"], callbacks["returned"])
        var open = original; open.followUpOpen = true
        XCTAssertEqual(callBackHistory([returned, open]).count, 0)
    }

    func testSeparateChannelsManualCompletionAndInterveningConnectionsStayDistinct() {
        let original = row("missed", "10")
        let returned = row("returned", "12") { $0.direction = "outbound"; $0.status = "ended"; $0.duration = 50 }
        var onMessenger = returned; onMessenger.channel = "messenger"; onMessenger.externalId = original.waId
        XCTAssertEqual(callBackHistory([original, onMessenger]).count, 0)
        var done = original; done.followUpDoneAt = returned.startedAt
        XCTAssertEqual(callBackHistory([done, returned]).count, 0)
        let inbound = row("inbound", "11") { $0.status = "completed"; $0.duration = 30 }
        XCTAssertEqual(callBackHistory([original, inbound, returned]).count, 0)
        var live = inbound; live.status = "answered"
        XCTAssertEqual(callBackHistory([original, live, returned]).count, 0)
    }

    func testAnAudioFailedAttemptReturnsNothing() {
        let original = row("missed", "10")
        let failed = row("failed", "11") { $0.direction = "outbound"; $0.status = "failed"; $0.audioFailed = true; $0.duration = 20 }
        XCTAssertEqual(callBackHistory([original, failed]).count, 0)
        let returned = row("returned", "12") { $0.direction = "outbound"; $0.status = "completed"; $0.duration = 40 }
        XCTAssertNotNil(callBackHistory([original, failed, returned])["returned"])
    }

    func testAWhatsAppAccountIdIsTheHandleWhenThereIsNoNumber() {
        let account = "KE." + String(repeating: "Ab", count: 8)
        let original = row("missed", "10") { $0.waId = nil; $0.externalId = account }
        let returned = row("returned", "11") { $0.waId = nil; $0.externalId = account; $0.direction = "outbound"; $0.status = "completed"; $0.duration = 9 }
        XCTAssertNotNil(callBackHistory([original, returned])["returned"])
    }

    func testRowsReadCallbackAnsweredRetryAndAudioFailed() {
        let original = row("missed", "10")
        let returned = row("returned", "11") { $0.direction = "outbound"; $0.status = "completed"; $0.duration = 45 }
        let r = callRowView(returned, callBackHistory([original, returned])["returned"])
        XCTAssertEqual(r.label, "Callback answered")
        XCTAssertEqual(r.tone, .answered)
        XCTAssertEqual(r.glyph, .returned)
        XCTAssertEqual(r.original, original)

        let open = row("open", "10") { $0.followUpOpen = true }
        let tried = row("tried", "15") { $0.direction = "outbound"; $0.status = "no_answer" }
        let retry = callRowView(open, callBackHistory([open, tried])["open"])
        XCTAssertEqual(retry.label, "No answer")
        XCTAssertEqual(retry.retry?.attempt, tried)
        XCTAssertEqual(retry.tone, .missed)

        let failed = callRowView(row("f", "12") { $0.status = "completed"; $0.audioFailed = true }, nil)
        XCTAssertEqual(failed.label, "Audio failed")
        XCTAssertEqual(failed.tone, .missed)
        XCTAssertEqual(failed.glyph, .missed)
        XCTAssertEqual(callRowView(row("m", "13"), nil).label, "Missed call")
        XCTAssertEqual(callRowView(row("i", "14") { $0.status = "completed"; $0.answeredAt = "x" }, nil).glyph, .incoming)
    }

    func testEachDayFeaturesFollowUpsAnsweredAndAudioFailuresThenFoldsTheRest() {
        let rows = [
            row("a", "50") { $0.followUpOpen = true },
            row("b", "40") { $0.status = "completed"; $0.answeredAt = "2026-12-12T09:40:05Z" },
            row("c", "30") { $0.status = "failed"; $0.audioFailed = true },
            row("d", "20") { $0.direction = "outbound"; $0.status = "cancelled" },
        ]
        let groups = dayGroups(rows) { _ in "Today" }
        XCTAssertEqual(groups.count, 1)
        let g = groups[0]
        XCTAssertEqual(g.pending.map(\.id), ["a"])
        XCTAssertEqual(g.answered.map(\.id), ["b"])
        XCTAssertEqual(g.audioFailed.map(\.id), ["c"])
        XCTAssertEqual(g.other.map(\.id), ["d"])
        XCTAssertTrue(g.otherFolded)
        XCTAssertFalse(dayGroups([rows[3]]) { _ in "Today" }[0].otherFolded)
    }

    func testTheTabletOpensTheNewestFollowUpAndShowsTheLatestCallbackAboveIt() {
        let original = row("missed", "10")
        let returned = row("returned", "11") { $0.direction = "outbound"; $0.status = "completed"; $0.duration = 45 }
        let owed = row("owed", "05") { $0.waId = "254711111111"; $0.followUpOpen = true }
        let rows = [returned, original, owed]
        let latest = latestAnsweredCallback(rows, callBackHistory(rows))
        XCTAssertEqual(latest?.id, "returned")
        XCTAssertEqual(firstToOpen(rows, latest)?.id, "owed")
        XCTAssertEqual(firstToOpen([returned, original], latest)?.id, "missed")
    }

    func testTheTimelineSaysAudioFailedNeverTalkTime() {
        let c = row("x", "10") { $0.status = "failed"; $0.audioFailed = true; $0.answeredAt = "2026-12-12T09:10:04Z"; $0.endedAt = "2026-12-12T09:10:30Z" }
        let steps = timelineSteps(c)
        XCTAssertEqual(steps[0].label, "Rang the team")
        XCTAssertEqual(steps[1].label, "Answered · after 4s")
        XCTAssertEqual(steps.last?.label, "Audio failed")
        XCTAssertEqual(steps.last?.tone, .danger)
        XCTAssertEqual(noRecordingLine(c), "The call didn’t connect. There’s no recording.")

        let ok = row("y", "10") { $0.status = "completed"; $0.answeredAt = "2026-12-12T09:10:04Z"; $0.duration = 76; $0.agentName = "Ann W" }
        XCTAssertEqual(timelineSteps(ok)[1].label, "Answered by Ann W · after 4s")
        XCTAssertEqual(timelineSteps(ok).last?.label, "Ended · 1:16 talk time")
        let missed = row("z", "10") { $0.endedAt = "2026-12-12T09:10:25Z" }
        XCTAssertEqual(timelineSteps(missed).last?.label, "Missed · rang 25s")
    }
}

/// apps/web/tests/callCard.test.mjs: the card's words, call back and handles.
final class CallCardTests: XCTestCase {
    private func call(_ f: (inout Call) -> Void = { _ in }) -> Call {
        var c = Call(waId: "254700111222", channel: "whatsapp", externalId: "254700111222", direction: "inbound", status: "completed")
        f(&c)
        return c
    }

    func testInboundAnsweredSaysWhoAndHowLong() {
        let v = callCardView(call { $0.agentName = "Everlyne Achieng"; $0.duration = 76 })
        XCTAssertEqual([v.title, v.outcome, v.who, v.duration], ["Incoming call", "Answered", "Answered by Everlyne", "1:16"])
        XCTAssertEqual(v.tone, .good)
    }

    func testACallWhoseAudioNeverConnectedShowsAudioFailedWithNoTalkTime() {
        let v = callCardView(call { $0.status = "failed"; $0.audioFailed = true; $0.direction = "outbound"; $0.agentName = "Everlyne Achieng"; $0.duration = 20 })
        XCTAssertEqual(v.title, "Outgoing call")
        XCTAssertEqual(v.outcome, "Audio failed")
        XCTAssertNil(v.duration)
        XCTAssertEqual(v.tone, .bad)
        XCTAssertEqual(callRowWords(call { $0.audioFailed = true }).label, "Audio failed")
    }

    func testInboundMissedIsOwedAndOffersCallBackOnWhatsApp() {
        let c = call { $0.status = "missed"; $0.followUpOpen = true }
        let v = callCardView(c)
        XCTAssertEqual(v.title, "Missed call")
        XCTAssertEqual(v.outcome, "Missed")
        XCTAssertNil(v.who)
        XCTAssertTrue(v.owed)
        XCTAssertTrue(canCallBack(c, messengerOutbound: false))
    }

    func testAWhatsAppAccountIdIsACallableHandleWithoutAPhoneNumber() {
        let account = "KE." + String(repeating: "Ab", count: 64)
        let c = call { $0.status = "missed"; $0.followUpOpen = true; $0.waId = nil; $0.externalId = account }
        XCTAssertEqual(callBackHandle(c), account)
        XCTAssertTrue(canCallBack(c, messengerOutbound: false))
        XCTAssertTrue(canCallBackOn(c, messengerOutbound: false))
        XCTAssertTrue(isWhatsAppAccountId(account))
        XCTAssertFalse(isWhatsAppAccountId("KE." + String(repeating: "A", count: 129)))
        XCTAssertFalse(isWhatsAppAccountId("254700111222"))
        XCTAssertFalse(isWhatsAppAccountId(nil))
        // The call screen names them, never a "+" before an account ID.
        var s = CallUiState(); s.from = account
        XCTAssertEqual(s.who, "WhatsApp caller")
        XCTAssertNil(s.number)
    }

    func testMissedButReturnedHasNoButton() {
        let c = call { $0.status = "missed"; $0.followUpDoneAt = "2026-10-05T10:00:00Z" }
        XCTAssertTrue(callCardView(c).returned)
        XCTAssertFalse(canCallBack(c, messengerOutbound: true))
    }

    func testCallbackRequestedAndDeclined() {
        let v = callCardView(call { $0.status = "callback"; $0.agentName = "Ann W"; $0.followUpOpen = true })
        XCTAssertEqual(v.outcome, "Callback requested")
        XCTAssertEqual(v.who, "Ann chose to call back")
        XCTAssertTrue(v.owed)
        let d = callCardView(call { $0.status = "declined"; $0.agentName = "Ben" })
        XCTAssertEqual([d.title, d.outcome, d.who], ["Incoming call", "Declined", "Declined by Ben"])
    }

    func testOutboundOutcomes() {
        XCTAssertEqual(callCardView(call { $0.direction = "outbound"; $0.agentName = "Ben"; $0.duration = 182 }).who, "Called by Ben")
        XCTAssertEqual(callCardView(call { $0.direction = "outbound"; $0.agentName = "Ben"; $0.duration = 182 }).duration, "3:02")
        XCTAssertEqual(callCardView(call { $0.direction = "outbound"; $0.status = "no_answer" }).outcome, "No answer")
        XCTAssertEqual(callCardView(call { $0.direction = "outbound"; $0.status = "rejected" }).outcome, "Declined by customer")
        XCTAssertEqual(callCardView(call { $0.direction = "outbound"; $0.status = "failed" }).outcome, "Didn't go through")
        XCTAssertFalse(canCallBack(call { $0.direction = "outbound"; $0.status = "no_answer" }, messengerOutbound: true))
    }

    func testMessengerCallsBackOnlyWhileMessengerCanCall() {
        let c = call { $0.status = "missed"; $0.channel = "messenger"; $0.waId = nil; $0.externalId = "6123456789012345"; $0.followUpOpen = true }
        XCTAssertEqual(callCardView(c).app, "Messenger")
        XCTAssertFalse(canCallBack(c, messengerOutbound: false))
        XCTAssertTrue(canCallBack(c, messengerOutbound: true))
        XCTAssertEqual(callBackHandle(c), "6123456789012345")
    }

    func testLiveCallsOweNothingAndLegacyEndedReadsAnswered() {
        let r = callCardView(call { $0.status = "ringing" })
        let a = callCardView(call { $0.status = "answered"; $0.agentName = "Ann" })
        XCTAssertTrue(r.live && a.live)
        XCTAssertEqual(a.who, "Answered by Ann")
        XCTAssertFalse(r.owed || a.owed)
        let e = callCardView(call { $0.status = "ended"; $0.duration = 3725 })
        XCTAssertEqual([e.outcome, e.duration], ["Answered", "1:02:05"])
        XCTAssertNil(fmtDuration(0))
        XCTAssertEqual(fmtDuration(9), "0:09")
    }

    func testTranscriptStateFoldsLegacyStatuses() {
        XCTAssertEqual(transcriptState(CallTranscript(status: "pending")), "queued")
        XCTAssertEqual(transcriptState(CallTranscript(status: "failed:over_budget")), "failed")
        XCTAssertEqual(transcriptState(CallTranscript(status: "whatever", state: "done")), "done")
        XCTAssertEqual(transcriptFailureText(CallTranscript(status: "failed:provider_timeout")), "provider timeout")
        XCTAssertEqual(transcriptFailureText(CallTranscript(status: "failed:x", failure: "budget used")), "budget used")
        XCTAssertNil(transcriptFailureText(CallTranscript(status: "failed")))
    }

    func testPricesAreReadFromTheRowNeverSpreadIntoLetters() {
        XCTAssertEqual(callPrices(JSONValue.parse(#"{"prices":["KES 4,500 each"," "]}"#)), ["KES 4,500 each"])
        XCTAssertEqual(callPrices(JSONValue.parse(#"{"prices":"KES 100"}"#)), [])
        XCTAssertEqual(callPrices(nil), [])
    }

    func testTheRowDecodesAudioFailed() throws {
        let c = try NeemaJSON.decode(Call.self, from: JSONValue.parse(#"{"call_id":"a","status":"failed","audio_failed":true}"#)!)
        XCTAssertTrue(c.audioFailed)
        let old = try NeemaJSON.decode(Call.self, from: JSONValue.parse(#"{"call_id":"a","status":"completed"}"#)!)
        XCTAssertFalse(old.audioFailed)
    }
}

/// CallAudioReportsCard.tsx: a report as text, and Copy all.
final class CallAudioReportsTests: XCTestCase {
    private let r = CallAudioReport(
        at: "2026-12-12T09:00:00Z", agent: "Ann", stage: "ended_before_audio", direction: "outbound",
        connection: "failed", ice: "failed", gathering: "complete", local: ["host": 2, "srflx": 1, "relay": 0], remote: ["relay": 1],
        pair: "none", relayOffered: true, relayErrors: 1, seconds: 21, client: "android", platform: "Android · WhatsApp call",
        network: "wifi", reading: "No relay path"
    )

    func testAReportReadsAsTheWebWritesIt() {
        XCTAssertEqual(callAudioReportText(r, when: { _ in "AT" }), [
            "Call ended before audio connected · AT",
            "No relay path",
            "outbound call · android · Android · WhatsApp call · network wifi · Ann",
            "Paths this device found: 2 direct, 1 via STUN",
            "Paths WhatsApp offered: 1 via relay",
            "Path chosen: none",
            "Our relay offered: yes · relay errors: 1",
            "States: connection failed, ice failed, gathering complete · 21s",
        ].joined(separator: "\n"))
        let bare = callAudioReportText(CallAudioReport(), when: { _ in "" })
        XCTAssertTrue(bare.hasPrefix("? · \n? call · ? · device unknown · network unknown"))
        XCTAssertTrue(bare.contains("Paths this device found: none"))
    }

    func testCopyAllStartsWithTheRelayAndTheCounts() {
        let text = callAudioReportsText(CallAudioReports(count: 1, byReading: ["No relay path": 1], items: [r], relay: false), when: { _ in "AT" })
        XCTAssertTrue(text.hasPrefix("Our own relay: OFF\nReports: 1\n1 × No relay path\n\nCall ended before audio connected · AT"))
    }

    func testTheReportsDecode() throws {
        let raw = #"{"count":1,"by_reading":{"No relay path":1},"relay":true,"items":[{"stage":"ice_failed","local":{"host":2},"relay_offered":true,"seconds":20}]}"#
        let d = try NeemaJSON.decode(CallAudioReports.self, from: JSONValue.parse(raw)!)
        XCTAssertTrue(d.relay)
        XCTAssertEqual(d.items.first?.stage, "ice_failed")
        XCTAssertEqual(d.items.first?.local["host"], 2)
        XCTAssertEqual(d.byReading.first?.0, "No relay path")
    }
}
