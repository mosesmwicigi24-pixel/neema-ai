package ke.co.bethanyhouse.neema.calls

import ke.co.bethanyhouse.neema.core.model.Call
import ke.co.bethanyhouse.neema.core.model.CallTranscript
import ke.co.bethanyhouse.neema.feature.calls.CallAudioReport
import ke.co.bethanyhouse.neema.feature.calls.CallAudioReports
import ke.co.bethanyhouse.neema.feature.calls.CallBack
import ke.co.bethanyhouse.neema.feature.calls.CardTone
import ke.co.bethanyhouse.neema.feature.calls.RowGlyph
import ke.co.bethanyhouse.neema.feature.calls.RowTone
import ke.co.bethanyhouse.neema.feature.calls.StepTone
import ke.co.bethanyhouse.neema.feature.calls.callAudioReportText
import ke.co.bethanyhouse.neema.feature.calls.callAudioReportsText
import ke.co.bethanyhouse.neema.feature.calls.callBackHandle
import ke.co.bethanyhouse.neema.feature.calls.callBackHistory
import ke.co.bethanyhouse.neema.feature.calls.callCardView
import ke.co.bethanyhouse.neema.feature.calls.callPrices
import ke.co.bethanyhouse.neema.feature.calls.callRowView
import ke.co.bethanyhouse.neema.feature.calls.callRowWords
import ke.co.bethanyhouse.neema.feature.calls.canCallBack
import ke.co.bethanyhouse.neema.feature.calls.canCallBackOn
import ke.co.bethanyhouse.neema.feature.calls.dayGroups
import ke.co.bethanyhouse.neema.feature.calls.firstToOpen
import ke.co.bethanyhouse.neema.feature.calls.fmtDuration
import ke.co.bethanyhouse.neema.feature.calls.isWhatsAppAccountId
import ke.co.bethanyhouse.neema.feature.calls.latestAnsweredCallback
import ke.co.bethanyhouse.neema.feature.calls.noRecordingLine
import ke.co.bethanyhouse.neema.feature.calls.timelineSteps
import ke.co.bethanyhouse.neema.feature.calls.transcriptFailureText
import ke.co.bethanyhouse.neema.feature.calls.transcriptState
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

/** apps/web/tests/callHistory.test.mjs: relating a missed call to the attempt that returned it. */
class CallHistoryTest {
    private fun row(id: String, minute: String, f: (Call) -> Call = { it }) = f(
        Call(id = id, callId = id, channel = "whatsapp", waId = "254700000000", direction = "inbound",
            startedAt = "2026-12-12T09:$minute:00Z", status = "missed"),
    )

    @Test fun anUnansweredAttemptKeepsTheOriginalOpenAndUsesTheNewestOutcome() {
        val original = row("missed", "10") { it.copy(followUpOpen = true) }
        val first = row("first", "15") { it.copy(direction = "outbound", status = "no_answer") }
        val second = row("second", "20") { it.copy(direction = "outbound", status = "no_answer") }
        val callbacks = callBackHistory(listOf(second, first, original))
        assertEquals(CallBack(original, second, false), callbacks["missed"])
        assertFalse(callbacks.containsKey("second"))
    }

    @Test fun aConnectedOutboundAttemptIsACallbackAfterTheServerClosesTheFollowUp() {
        val original = row("missed", "10")
        val returned = row("returned", "11") { it.copy(direction = "outbound", status = "completed", duration = 45) }
        val callbacks = callBackHistory(listOf(returned, original))
        assertEquals(CallBack(original, returned, true), callbacks["returned"])
        assertSame(callbacks["missed"], callbacks["returned"])
        assertEquals(0, callBackHistory(listOf(returned, original.copy(followUpOpen = true))).size)
    }

    @Test fun separateChannelsManualCompletionAndInterveningConnectionsStayDistinct() {
        val original = row("missed", "10")
        val returned = row("returned", "12") { it.copy(direction = "outbound", status = "ended", duration = 50) }
        assertEquals(0, callBackHistory(listOf(original, returned.copy(channel = "messenger", externalId = original.waId))).size)
        assertEquals(0, callBackHistory(listOf(original.copy(followUpDoneAt = returned.startedAt), returned)).size)
        val inbound = row("inbound", "11") { it.copy(status = "completed", duration = 30) }
        assertEquals(0, callBackHistory(listOf(original, inbound, returned)).size)
        assertEquals(0, callBackHistory(listOf(original, inbound.copy(status = "answered"), returned)).size)
    }

    @Test fun anAudioFailedAttemptReturnsNothing() {
        val original = row("missed", "10")
        val failed = row("failed", "11") { it.copy(direction = "outbound", status = "failed", audioFailed = true, duration = 20) }
        assertEquals(0, callBackHistory(listOf(original, failed)).size)
        // …and does not end the follow-up: a real callback after it still counts.
        val returned = row("returned", "12") { it.copy(direction = "outbound", status = "completed", duration = 40) }
        assertTrue(callBackHistory(listOf(original, failed, returned)).containsKey("returned"))
    }

    @Test fun aWhatsAppAccountIdIsTheHandleWhenThereIsNoNumber() {
        val account = "KE." + "Ab".repeat(8)
        val original = row("missed", "10") { it.copy(waId = null, externalId = account) }
        val returned = row("returned", "11") { it.copy(waId = null, externalId = account, direction = "outbound", status = "completed", duration = 9) }
        assertTrue(callBackHistory(listOf(original, returned)).containsKey("returned"))
    }

    @Test fun rowsReadCallbackAnsweredRetryAndAudioFailed() {
        val original = row("missed", "10")
        val returned = row("returned", "11") { it.copy(direction = "outbound", status = "completed", duration = 45) }
        val cbs = callBackHistory(listOf(original, returned))
        val r = callRowView(returned, cbs["returned"])
        assertEquals(listOf("Callback answered", RowTone.Answered, RowGlyph.Returned), listOf(r.label, r.tone, r.glyph))
        assertSame(original, r.original)

        val open = row("open", "10") { it.copy(followUpOpen = true) }
        val tried = row("tried", "15") { it.copy(direction = "outbound", status = "no_answer") }
        val retry = callRowView(open, callBackHistory(listOf(open, tried))["open"])
        assertEquals("No answer", retry.label)
        assertEquals(tried, retry.retry?.attempt)
        assertEquals(RowTone.Missed, retry.tone)

        val failed = callRowView(row("f", "12") { it.copy(status = "completed", audioFailed = true) }, null)
        assertEquals(listOf("Audio failed", RowTone.Missed, RowGlyph.Missed), listOf(failed.label, failed.tone, failed.glyph))
        assertEquals("Missed call", callRowView(row("m", "13"), null).label)
        assertEquals(RowGlyph.Incoming, callRowView(row("i", "14") { it.copy(status = "completed", answeredAt = "x") }, null).glyph)
    }

    @Test fun eachDayFeaturesFollowUpsAnsweredAndAudioFailuresThenFoldsTheRest() {
        val rows = listOf(
            row("a", "50") { it.copy(followUpOpen = true) },
            row("b", "40") { it.copy(status = "completed", answeredAt = "2026-12-12T09:40:05Z") },
            row("c", "30") { it.copy(status = "failed", audioFailed = true) },
            row("d", "20") { it.copy(direction = "outbound", status = "cancelled") },
        )
        val g = dayGroups(rows) { "Today" }.single()
        assertEquals(listOf("a"), g.pending.map { it.id })
        assertEquals(listOf("b"), g.answered.map { it.id })
        assertEquals(listOf("c"), g.audioFailed.map { it.id })
        assertEquals(listOf("d"), g.other.map { it.id })
        assertTrue(g.otherFolded)
        assertFalse(dayGroups(listOf(rows[3])) { "Today" }.single().otherFolded)
    }

    @Test fun theTabletOpensTheNewestFollowUpAndShowsTheLatestCallbackAboveIt() {
        val original = row("missed", "10")
        val returned = row("returned", "11") { it.copy(direction = "outbound", status = "completed", duration = 45) }
        val owed = row("owed", "05") { it.copy(waId = "254711111111", followUpOpen = true) }
        val rows = listOf(returned, original, owed)
        val latest = latestAnsweredCallback(rows, callBackHistory(rows))
        assertEquals("returned", latest?.id)
        assertEquals("owed", firstToOpen(rows, latest)?.id)
        assertEquals("missed", firstToOpen(listOf(returned, original), latest)?.id)
    }

    @Test fun theTimelineSaysAudioFailedNeverTalkTime() {
        val c = row("x", "10") { it.copy(status = "failed", audioFailed = true, answeredAt = "2026-12-12T09:10:04Z", endedAt = "2026-12-12T09:10:30Z", duration = null) }
        val steps = timelineSteps(c)
        assertEquals("Rang the team", steps[0].label)
        assertEquals("Answered · after 4s", steps[1].label)
        assertEquals("Audio failed", steps.last().label)
        assertEquals(StepTone.Danger, steps.last().tone)
        assertEquals("The call didn’t connect. There’s no recording.", noRecordingLine(c))

        val ok = row("y", "10") { it.copy(status = "completed", answeredAt = "2026-12-12T09:10:04Z", duration = 76, agentName = "Ann W") }
        assertEquals("Answered by Ann W · after 4s", timelineSteps(ok)[1].label)
        assertEquals("Ended · 1:16 talk time", timelineSteps(ok).last().label)
        val missed = row("z", "10") { it.copy(endedAt = "2026-12-12T09:10:25Z") }
        assertEquals("Missed · rang 25s", timelineSteps(missed).last().label)
    }
}

/** apps/web/tests/callCard.test.mjs: the card's words, call back and handles. */
class CallCardTest {
    private fun call(f: (Call) -> Call = { it }) = f(
        Call(status = "completed", direction = "inbound", channel = "whatsapp", waId = "254700111222", externalId = "254700111222"),
    )

    @Test fun inboundAnsweredSaysWhoAndHowLong() {
        val v = callCardView(call { it.copy(agentName = "Everlyne Achieng", duration = 76) })
        assertEquals(listOf("Incoming call", "Answered", "Answered by Everlyne", "1:16"), listOf(v.title, v.outcome, v.who, v.duration))
        assertEquals(CardTone.Good, v.tone)
    }

    @Test fun aCallWhoseAudioNeverConnectedShowsAudioFailedWithNoTalkTime() {
        val v = callCardView(call { it.copy(status = "failed", audioFailed = true, direction = "outbound", agentName = "Everlyne Achieng", duration = 20) })
        assertEquals(listOf("Outgoing call", "Audio failed", null), listOf(v.title, v.outcome, v.duration))
        assertEquals(CardTone.Bad, v.tone)
        assertEquals("Audio failed", callRowWords(call { it.copy(audioFailed = true) }).label)
    }

    @Test fun inboundMissedIsOwedAndOffersCallBackOnWhatsApp() {
        val c = call { it.copy(status = "missed", followUpOpen = true) }
        val v = callCardView(c)
        assertEquals(listOf("Missed call", "Missed", null, true), listOf(v.title, v.outcome, v.who, v.owed))
        assertTrue(canCallBack(c, false))
    }

    @Test fun aWhatsAppAccountIdIsACallableHandleWithoutAPhoneNumber() {
        val account = "KE." + "Ab".repeat(64)
        val c = call { it.copy(status = "missed", followUpOpen = true, waId = null, externalId = account) }
        assertEquals(account, callBackHandle(c))
        assertTrue(canCallBack(c, false))
        assertTrue(canCallBackOn(c, false))
        assertTrue(isWhatsAppAccountId(account))
        assertFalse(isWhatsAppAccountId("KE." + "A".repeat(129)))
        assertFalse(isWhatsAppAccountId("254700111222"))
        assertFalse(isWhatsAppAccountId(null))
    }

    @Test fun missedButReturnedHasNoButton() {
        val c = call { it.copy(status = "missed", followUpDoneAt = "2026-10-05T10:00:00Z") }
        assertTrue(callCardView(c).returned)
        assertFalse(canCallBack(c, true))
    }

    @Test fun callbackRequestedAndDeclined() {
        val v = callCardView(call { it.copy(status = "callback", agentName = "Ann W", followUpOpen = true) })
        assertEquals(listOf("Callback requested", "Ann chose to call back", true), listOf(v.outcome, v.who, v.owed))
        val d = callCardView(call { it.copy(status = "declined", agentName = "Ben") })
        assertEquals(listOf("Incoming call", "Declined", "Declined by Ben"), listOf(d.title, d.outcome, d.who))
    }

    @Test fun outboundOutcomes() {
        assertEquals("Called by Ben", callCardView(call { it.copy(direction = "outbound", agentName = "Ben", duration = 182) }).who)
        assertEquals("3:02", callCardView(call { it.copy(direction = "outbound", agentName = "Ben", duration = 182) }).duration)
        assertEquals("No answer", callCardView(call { it.copy(direction = "outbound", status = "no_answer") }).outcome)
        assertEquals("Declined by customer", callCardView(call { it.copy(direction = "outbound", status = "rejected") }).outcome)
        assertEquals("Didn't go through", callCardView(call { it.copy(direction = "outbound", status = "failed") }).outcome)
        assertFalse(canCallBack(call { it.copy(direction = "outbound", status = "no_answer") }, true))
    }

    @Test fun messengerCallsBackOnlyWhileMessengerCanCall() {
        val c = call { it.copy(status = "missed", channel = "messenger", waId = null, externalId = "6123456789012345", followUpOpen = true) }
        assertEquals("Messenger", callCardView(c).app)
        assertFalse(canCallBack(c, false))
        assertTrue(canCallBack(c, true))
        assertEquals("6123456789012345", callBackHandle(c))
    }

    @Test fun liveCallsOweNothingAndLegacyEndedReadsAnswered() {
        val r = callCardView(call { it.copy(status = "ringing") })
        val a = callCardView(call { it.copy(status = "answered", agentName = "Ann") })
        assertTrue(r.live && a.live)
        assertEquals("Answered by Ann", a.who)
        assertFalse(r.owed || a.owed)
        val e = callCardView(call { it.copy(status = "ended", duration = 3725) })
        assertEquals(listOf("Answered", "1:02:05"), listOf(e.outcome, e.duration))
        assertNull(fmtDuration(0))
        assertEquals("0:09", fmtDuration(9))
    }

    @Test fun transcriptStateFoldsLegacyStatuses() {
        assertEquals("queued", transcriptState(CallTranscript(status = "pending")))
        assertEquals("failed", transcriptState(CallTranscript(status = "failed:over_budget")))
        assertEquals("done", transcriptState(CallTranscript(status = "whatever", state = "done")))
        assertEquals("provider timeout", transcriptFailureText(CallTranscript(status = "failed:provider_timeout")))
        assertEquals("budget used", transcriptFailureText(CallTranscript(status = "failed:x", failure = "budget used")))
        assertNull(transcriptFailureText(CallTranscript(status = "failed")))
    }

    @Test fun pricesAreReadFromTheRowNeverSpreadIntoLetters() {
        val j = Json.parseToJsonElement("""{"prices":["KES 4,500 each"," "]}""") as JsonObject
        assertEquals(listOf("KES 4,500 each"), callPrices(j))
        assertEquals(emptyList<String>(), callPrices(Json.parseToJsonElement("""{"prices":"KES 100"}""")))
        assertEquals(emptyList<String>(), callPrices(null))
    }
}

/** CallAudioReportsCard.tsx: a report as text, and Copy all. */
class CallAudioReportsTest {
    private val r = CallAudioReport(
        at = "2026-12-12T09:00:00Z", stage = "ended_before_audio", direction = "outbound", client = "android",
        platform = "Android · WhatsApp call", network = "wifi", agent = "Ann", reading = "No relay path",
        local = mapOf("host" to 2, "srflx" to 1, "relay" to 0), remote = mapOf("relay" to 1), pair = "none",
        relayOffered = true, relayErrors = 1, connection = "failed", ice = "failed", gathering = "complete", seconds = 21,
    )

    @Test fun aReportReadsAsTheWebWritesIt() {
        assertEquals(
            listOf(
                "Call ended before audio connected · AT",
                "No relay path",
                "outbound call · android · Android · WhatsApp call · network wifi · Ann",
                "Paths this device found: 2 direct, 1 via STUN",
                "Paths WhatsApp offered: 1 via relay",
                "Path chosen: none",
                "Our relay offered: yes · relay errors: 1",
                "States: connection failed, ice failed, gathering complete · 21s",
            ).joinToString("\n"),
            callAudioReportText(r) { "AT" },
        )
        val bare = callAudioReportText(CallAudioReport()) { "" }
        assertTrue(bare.startsWith("? · \n? call · ? · device unknown · network unknown"))
        assertTrue(bare.contains("Paths this device found: none"))
    }

    @Test fun copyAllStartsWithTheRelayAndTheCounts() {
        val text = callAudioReportsText(CallAudioReports(count = 1, byReading = mapOf("No relay path" to 1), items = listOf(r), relay = false)) { "AT" }
        assertTrue(text.startsWith("Our own relay: OFF\nReports: 1\n1 × No relay path\n\nCall ended before audio connected · AT"))
    }
}
