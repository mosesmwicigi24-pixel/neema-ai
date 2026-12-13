package ke.co.bethanyhouse.neema.feature.calls

import ke.co.bethanyhouse.neema.core.model.Call
import ke.co.bethanyhouse.neema.core.util.Fmt
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull

// Pure logic behind the Calls history and details (web lib/callHistory.ts,
// lib/callCard.ts, lib/callStatus.ts and CallsView.tsx's row / timeline rules),
// kept free of Compose so app/src/test proves it the way apps/web/tests does.

// ── lib/callCard.ts: handles ──────────────────────────────────────────────

private val ACCOUNT_ID = Regex("^[A-Z]{2}\\.[A-Za-z0-9]{1,128}$")

/** A WhatsApp account ID ("KE.Ab12…"): a customer WhatsApp reaches without a phone number. */
fun isWhatsAppAccountId(value: String?): Boolean = value != null && ACCOUNT_ID.matches(value)

/** The handle a call back dials: the number (or account ID) on WhatsApp, the PSID on Messenger. */
fun callBackHandle(c: Call): String =
    if (c.channel.lowercase() == MESSENGER) c.externalId.orEmpty()
    else c.waId?.takeIf { it.isNotEmpty() } ?: c.externalId.orEmpty()

/**
 * CallsView.tsx `canCallBack`: a call back goes out on the call's own app —
 * Messenger only while it can call, WhatsApp to a number or an account ID.
 */
fun canCallBackOn(c: Call, messengerOutbound: Boolean): Boolean =
    if (channelOf(c.channel) == MESSENGER) !c.externalId.isNullOrEmpty() && messengerOutbound
    else !c.waId.isNullOrEmpty() || isWhatsAppAccountId(c.externalId)

// ── lib/callCard.ts: the card's words ─────────────────────────────────────

enum class CardTone { Good, Bad, Warn, Muted, Live }

data class CallCardView(
    val title: String,
    val outcome: String,
    val tone: CardTone,
    val who: String?,
    val duration: String?,
    val live: Boolean = false,
    val owed: Boolean = false,
    val returned: Boolean = false,
    val app: String,
)

/** "1:16" / "1:02:05" — null for a call with no talk time. */
fun fmtDuration(s: Int?): String? {
    if (s == null || s <= 0) return null
    val h = s / 3600
    val m = (s % 3600) / 60
    val sec = s % 60
    return if (h > 0) "$h:${m.toString().padStart(2, '0')}:${sec.toString().padStart(2, '0')}" else "$m:${sec.toString().padStart(2, '0')}"
}

/** One rule per line, so a call reads the same for every outcome the log can hold. */
fun callCardView(c: Call): CallCardView {
    val out = c.direction == "outbound"
    val agent = agentFirst(c.agentName)
    val app = if (c.channel.lowercase() == MESSENGER) "Messenger" else "WhatsApp"
    val status = if (c.status == "ended") "completed" else c.status
    val dir = if (out) "Outgoing call" else "Incoming call"
    val took = agent?.let { if (out) "Called by $it" else "Answered by $it" }
    val called = agent?.let { "Called by $it" }
    fun v(title: String, outcome: String, tone: CardTone, who: String?, duration: String? = null, live: Boolean = false, owed: Boolean = false, returned: Boolean = false) =
        CallCardView(title, outcome, tone, who, duration, live, owed, returned, app)
    if (c.audioFailed) return v(dir, "Audio failed", CardTone.Bad, took)
    return when (status) {
        "ringing" -> v(if (out) "Calling…" else "Incoming call", if (out) "Ringing" else "Ringing now", CardTone.Live, if (out) called else null, live = true)
        "answered" -> v(dir, "On the call now", CardTone.Live, took, live = true)
        "completed" -> v(dir, "Answered", CardTone.Good, took, duration = fmtDuration(c.duration))
        "missed", "callback" -> {
            val owed = c.followUpOpen && c.followUpDoneAt == null
            v("Missed call", if (status == "callback") "Callback requested" else "Missed", CardTone.Bad,
                if (status == "callback" && agent != null) "$agent chose to call back" else null, owed = owed, returned = !owed)
        }
        "declined" -> v("Incoming call", "Declined", CardTone.Warn, agent?.let { "Declined by $it" })
        "no_answer" -> v("Outgoing call", "No answer", CardTone.Bad, called)
        "rejected" -> v("Outgoing call", "Declined by customer", CardTone.Bad, called)
        "cancelled" -> v("Outgoing call", "Cancelled", CardTone.Muted, called)
        "failed" -> v("Outgoing call", "Didn't go through", CardTone.Bad, called)
        else -> v(dir, "Call", CardTone.Muted, null)
    }
}

/**
 * callCard.ts `canCallBack`: offered only on a call owed to the customer, on an
 * app that can place calls now (Messenger only while the server says it can).
 */
fun canCallBack(c: Call, messengerOutbound: Boolean): Boolean {
    if (!callCardView(c).owed) return false
    val handle = callBackHandle(c)
    if (c.channel.lowercase() == MESSENGER) return handle.any { it.isDigit() } && messengerOutbound
    return isWhatsAppAccountId(handle) || handle.count { it.isDigit() } >= 7
}

// ── lib/callHistory.ts ────────────────────────────────────────────────────

/** A missed call and the attempt that returned it (or, unanswered, the newest try). */
data class CallBack(val original: Call, val attempt: Call, val answered: Boolean)

private val CONNECTED = setOf("answered", "completed", "ended")

/** Relate recent attempts only when the recorded channel, handle and outcome agree. */
fun callBackHistory(rows: List<Call>): Map<String, CallBack> {
    val callbacks = HashMap<String, CallBack>()
    val missed = HashMap<String, Pair<Call, Long>>()
    val ordered = rows.mapNotNull { r -> Fmt.millis(r.startedAt)?.let { r to it } }.sortedBy { it.second }
    for ((row, timestamp) in ordered) {
        val channel = row.channel.ifEmpty { WHATSAPP }
        val handle = (if (channel == MESSENGER) row.externalId else row.waId?.takeIf { it.isNotEmpty() } ?: row.externalId)
        if (handle.isNullOrEmpty()) continue
        val key = "$channel:$handle"
        if (row.status == "missed" || row.status == "callback") {
            if (row.followUpDoneAt != null) missed.remove(key) else missed[key] = row to timestamp
            continue
        }
        val previous = missed[key]
        if (previous == null || timestamp <= previous.second) continue
        val original = previous.first
        val connected = !row.audioFailed && row.status in CONNECTED
        val answered = row.status != "answered" && connected && (row.answeredAt != null || (row.duration ?: 0) > 0)
        if (row.direction == "outbound" && answered && !original.followUpOpen) {
            val cb = CallBack(original, row, true)
            callbacks[original.callId] = cb
            callbacks[row.callId] = cb
        } else if (row.direction == "outbound" && row.status == "no_answer" && original.followUpOpen) {
            callbacks[original.callId] = CallBack(original, row, false)
        }
        if (connected) missed.remove(key)
    }
    return callbacks
}

// ── CallsView.tsx: a row ──────────────────────────────────────────────────

/** The row's colour family: its icon tile and outcome word. */
enum class RowTone { Missed, Answered, Other }

/** The row's glyph: the Figma's missed / incoming handsets, a plain phone, or the answered-callback handset. */
enum class RowGlyph { Missed, Incoming, Phone, Returned }

data class CallRowView(
    val label: String,
    val tone: RowTone,
    val glyph: RowGlyph,
    /** This row is the attempt that answered a missed call. */
    val returned: Boolean,
    /** A call back to this missed call went unanswered (the attempt). */
    val retry: CallBack?,
    /** The missed call this attempt returned. */
    val original: Call?,
)

fun callRowView(c: Call, callback: CallBack?): CallRowView {
    val w = callRowWords(c)
    val returned = callback?.answered == true && callback.attempt.callId == c.callId
    val retry = callback?.takeIf { !it.answered }
    val label = when {
        returned -> "Callback answered"
        retry != null -> "No answer"
        c.status == "missed" -> "Missed call"
        else -> w.label
    }
    val tone = when {
        c.audioFailed || c.followUpOpen || c.status in setOf("missed", "no_answer", "failed", "rejected") -> RowTone.Missed
        w.tone == CallTone.Live || returned || c.answeredAt != null || c.status == "completed" || c.status == "ended" -> RowTone.Answered
        else -> RowTone.Other
    }
    val glyph = when {
        tone == RowTone.Missed -> RowGlyph.Missed
        returned -> RowGlyph.Returned
        c.direction == "outbound" -> RowGlyph.Phone
        else -> RowGlyph.Incoming
    }
    return CallRowView(label, tone, glyph, returned, retry, if (returned) callback?.original else null)
}

/** One day of the history: follow-ups first, then answered calls, audio failures, and the rest folded away. */
data class DayGroup(
    val label: String,
    val pending: List<Call>,
    val answered: List<Call>,
    val audioFailed: List<Call>,
    val other: List<Call>,
) {
    /** "Other calls (n)" folds away only when something above it is featured. */
    val otherFolded: Boolean get() = pending.isNotEmpty() || answered.isNotEmpty() || audioFailed.isNotEmpty()
}

fun dayGroups(rows: List<Call>, dayOf: (String?) -> String = { Fmt.dayLabel(it).ifEmpty { "Earlier" } }): List<DayGroup> {
    val days = ArrayList<Pair<String, MutableList<Call>>>()
    for (c in rows) {
        val label = dayOf(c.startedAt)
        val last = days.lastOrNull()
        if (last != null && last.first == label) last.second += c else days += label to mutableListOf(c)
    }
    return days.map { (label, list) ->
        val pending = list.filter { it.followUpOpen }
        val answered = list.filter { !it.followUpOpen && !it.audioFailed && (it.answeredAt != null || it.status in CONNECTED) }
        val failed = list.filter { it.audioFailed && !it.followUpOpen }
        val featured = (pending + answered + failed).map { it.callId }.toSet()
        DayGroup(label, pending, answered, failed, list.filter { it.callId !in featured })
    }
}

/** The newest call that is an answered callback: the tablet shows it above the open call. */
fun latestAnsweredCallback(rows: List<Call>, callbacks: Map<String, CallBack>): Call? =
    rows.firstOrNull { r -> callbacks[r.callId]?.let { it.answered && it.attempt.callId == r.callId } == true }

/** What opens first on a tablet: the newest follow-up, else the newest call that isn't the recent callback. */
fun firstToOpen(shown: List<Call>, recentCallback: Call?): Call? =
    shown.firstOrNull { it.followUpOpen } ?: shown.firstOrNull { it.callId != recentCallback?.callId }

// ── CallsView.tsx: the details ────────────────────────────────────────────

/** The audio connected (a talk happened), as the details' recording line reads it. */
fun callConnected(c: Call): Boolean = !c.audioFailed && (c.answeredAt != null || c.status == "completed" || c.status == "ended")

/** The status badge: "Missed call" or the status word; green only for a live call or one we answered. */
fun statusBadge(c: Call): Pair<String, Boolean> {
    val w = callRowWords(c)
    val positive = !c.audioFailed && (w.tone == CallTone.Live ||
        (c.direction != "outbound" && c.answeredAt != null && c.status !in setOf("missed", "callback")))
    return (if (c.status == "missed") "Missed call" else w.label) to positive
}

/** The detail's line under the recording heading when there is nothing to play. */
fun noRecordingLine(c: Call): String = when {
    callRowWords(c).tone == CallTone.Live -> "The call is still going."
    callConnected(c) -> "No recording was captured for this call."
    else -> "The call didn’t connect. There’s no recording."
}

enum class StepTone { Information, Positive, Danger }
data class TimelineStep(val label: String, val at: String?, val tone: StepTone)

/** "4:12", "" for none (lib/callStatus.ts fmtCallDuration). */
fun fmtCallDuration(s: Int?): String = if (s == null || s == 0) "" else "${s / 60}:${(s % 60).toString().padStart(2, '0')}"

/** Rang → answered by → ended, with the waits and the talk time. */
fun timelineSteps(c: Call): List<TimelineStep> {
    val out = c.direction == "outbound"
    val w = callRowWords(c)
    fun secs(a: String?, b: String?): Int? {
        val x = Fmt.millis(a) ?: return null
        val y = Fmt.millis(b) ?: return null
        return maxOf(0, Math.round((y - x) / 1000.0).toInt())
    }
    val rang = secs(c.startedAt, c.answeredAt ?: c.endedAt)
    val agent = c.agentName?.takeIf { it.isNotEmpty() }
    val steps = mutableListOf(
        TimelineStep(if (out) "Called${agent?.let { " by $it" } ?: ""}" else "Rang the team", c.startedAt, StepTone.Information),
    )
    if (c.answeredAt != null) {
        steps += TimelineStep(
            (if (out) "Customer answered" else "Answered${agent?.let { " by $it" } ?: ""}") + (rang?.let { " · after ${it}s" } ?: ""),
            c.answeredAt, StepTone.Positive,
        )
    }
    if (w.tone == CallTone.Live) {
        steps += TimelineStep(w.label, null, StepTone.Positive)
    } else {
        val talk = c.duration ?: secs(c.answeredAt, c.endedAt)
        val words = when {
            c.audioFailed -> w.label
            c.answeredAt != null || c.status == "completed" || c.status == "ended" ->
                "Ended" + fmtCallDuration(talk).takeIf { it.isNotEmpty() }?.let { " · $it talk time" }.orEmpty()
            else -> w.label + (if (rang != null) " · rang ${rang}s" else "") +
                (if (agent != null && c.status in setOf("declined", "callback", "cancelled")) " · $agent" else "")
        }
        val missedIcon = c.status == "missed" || c.status == "callback"
        steps += TimelineStep(words, c.endedAt, if (c.audioFailed || missedIcon) StepTone.Danger else StepTone.Positive)
    }
    return steps
}

/** The prices the call's brief names (insights.prices): read straight from the row, blanks dropped. */
fun callPrices(raw: JsonElement?): List<String> {
    fun text(e: JsonElement?): String? = when (e) {
        is JsonPrimitive -> e.contentOrNull?.trim()?.takeIf { it.isNotEmpty() && it != "null" }
        is JsonObject -> (e["name"] ?: e["text"] ?: e["title"])?.let(::text)
        else -> null
    }
    return when (val p = (raw as? JsonObject)?.get("prices")) {
        is JsonArray -> p.mapNotNull(::text)
        null, is JsonNull -> emptyList()
        else -> emptyList()   // never a string spread into letters (callFacts)
    }
}

// ── Settings → Call audio reports (CallAudioReportsCard.tsx) ──────────────

/** POST /admin/calls/{id}/conversation. */
@Serializable data class CallConversation(@SerialName("conversation_id") val conversationId: String = "")

/** One device report of a call whose audio did not connect. No customer number, no audio. */
@Serializable
data class CallAudioReport(
    val at: String? = null,
    val call: String? = null,
    val agent: String? = null,
    val stage: String? = null,
    val direction: String? = null,
    val connection: String? = null,
    val ice: String? = null,
    val gathering: String? = null,
    val local: Map<String, Int>? = null,
    val remote: Map<String, Int>? = null,
    val pair: String? = null,
    @SerialName("relay_offered") val relayOffered: Boolean? = null,
    @SerialName("relay_errors") val relayErrors: Int? = null,
    val seconds: Int? = null,
    val client: String? = null,
    val platform: String? = null,
    val network: String? = null,
    val reading: String? = null,
)

/** GET /admin/calls-diagnostics. */
@Serializable
data class CallAudioReports(
    val count: Int = 0,
    @SerialName("by_reading") val byReading: Map<String, Int> = emptyMap(),
    val items: List<CallAudioReport> = emptyList(),
    val relay: Boolean = false,
)

val AUDIO_STAGE: Map<String, String> = mapOf(
    "connect_guard" to "Answered, no audio after 20 seconds",
    "ended_before_audio" to "Call ended before audio connected",
    "ice_failed" to "No network path could be opened",
    "ice_lost" to "Connected, then the path was lost",
    "no_answer_sdp" to "WhatsApp's answer never arrived",
    "mic" to "Microphone could not be opened",
    "signalling" to "Call setup failed",
    "other" to "Other",
)
private val PATH_KIND = mapOf("host" to "direct", "srflx" to "via STUN", "prflx" to "peer", "relay" to "via relay")

fun audioStage(stage: String?): String = AUDIO_STAGE[stage.orEmpty()] ?: stage ?: "?"

private fun paths(c: Map<String, Int>?): String =
    c.orEmpty().filter { it.value > 0 }.map { (k, n) -> "$n ${PATH_KIND[k] ?: k}" }.ifEmpty { listOf("none") }.joinToString(", ")

/** One report as text, the web's exact lines (`when` is the device's local time). */
fun callAudioReportText(r: CallAudioReport, whenText: (String?) -> String = { it?.let(Fmt::dateTime).orEmpty() }): String = listOf(
    "${audioStage(r.stage)} · ${whenText(r.at)}",
    r.reading.orEmpty(),
    "${r.direction ?: "?"} call · ${r.client ?: "?"} · ${r.platform?.ifEmpty { null } ?: "device unknown"} · network ${r.network?.ifEmpty { null } ?: "unknown"}${r.agent?.let { " · $it" } ?: ""}",
    "Paths this device found: ${paths(r.local)}",
    "Paths WhatsApp offered: ${paths(r.remote)}",
    "Path chosen: ${if (!r.pair.isNullOrEmpty() && r.pair != "none") PATH_KIND[r.pair] ?: r.pair else "none"}",
    "Our relay offered: ${if (r.relayOffered == true) "yes" else "no"} · relay errors: ${r.relayErrors ?: 0}",
    "States: connection ${r.connection?.ifEmpty { null } ?: "?"}, ice ${r.ice?.ifEmpty { null } ?: "?"}, gathering ${r.gathering?.ifEmpty { null } ?: "?"} · ${r.seconds ?: 0}s",
).filter { it.isNotEmpty() }.joinToString("\n")

/** "Copy all": the relay, the counts per reading, then every report. */
fun callAudioReportsText(d: CallAudioReports, whenText: (String?) -> String = { it?.let(Fmt::dateTime).orEmpty() }): String = (
    listOf("Our own relay: ${if (d.relay) "ON" else "OFF"}", "Reports: ${d.count}") +
        d.byReading.map { (k, n) -> "$n × $k" } + "" +
        d.items.flatMap { listOf(callAudioReportText(it, whenText), "") }
    ).joinToString("\n")

/** The device's line under a report's title. */
fun audioReportLine(r: CallAudioReport): String =
    "${if (r.direction == "outbound") "Outgoing" else "Incoming"} · ${r.client ?: "?"} · ${r.platform?.ifEmpty { null } ?: "device unknown"} · ${r.network?.ifEmpty { null } ?: "network unknown"}" +
        (r.agent?.let { " · $it" } ?: "")

/**
 * The transcript's state in one word: the server's folded `state` when it
 * sends one, else `status` folded here (legacy pending → queued, failed:<why> → failed).
 */
fun transcriptState(t: ke.co.bethanyhouse.neema.core.model.CallTranscript): String {
    t.state?.trim()?.takeIf { it.isNotEmpty() }?.let { return it }
    val s = t.status.trim()
    return when {
        s == "pending" -> "queued"
        s == "failed" || s.startsWith("failed:") -> "failed"
        else -> s
    }
}

/** Why the transcript failed, in words: the server's, else the reason code made readable. */
fun transcriptFailureText(t: ke.co.bethanyhouse.neema.core.model.CallTranscript): String? =
    t.failure?.takeIf { it.isNotBlank() }
        ?: t.status.trim().takeIf { it.startsWith("failed:") }?.removePrefix("failed:")?.replace('_', ' ')?.takeIf { it.isNotBlank() }

/** The details have recording notes to show (a recording, a summary, insights or a transcript job). */
fun hasCallNotes(c: Call): Boolean =
    c.hasRecording || !c.summary.isNullOrEmpty() || c.insightsRaw is JsonObject || (c.transcriptStatus != null && c.transcriptStatus != "none")
