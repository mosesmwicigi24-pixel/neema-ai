package ke.co.bethanyhouse.neema.feature.conversations.customer

import ke.co.bethanyhouse.neema.core.model.ActivityEvent
import ke.co.bethanyhouse.neema.core.model.PaymentEvidence

// Port of apps/web/src/lib/customerJourney.ts — what the Activity panel shows.
// Pure functions, unit-tested against the web's own cases (CustomerJourneyTest).

/**
 * Payment status belongs to an order. A linked profile or another chat is
 * insufficient, and an older confirmation must never conceal a new claim.
 * The newest claim leads, then the staff-confirmed orders, newest first.
 */
fun threadEvidence(lists: EvidenceLists, id: String, person: String? = null): List<PaymentEvidence> {
    val who = person?.ifEmpty { null } ?: id
    fun matches(e: PaymentEvidence) = e.conversationId == id && e.person == who
    val newest = compareByDescending<PaymentEvidence> { evidenceMillis(it.at) ?: Long.MIN_VALUE }
    val paid = lists.paid.filter { e ->
        matches(e) || (e.person == who && e.reports?.any { it.conversationId == id } == true)
    }
    return lists.pending.filter(::matches).sortedWith(newest) + paid.sortedWith(newest)
}

/** One line of the Activity ledger: an activity event or a payment record. */
sealed class JourneyEntry {
    abstract val at: String?
    abstract val key: String
    data class Activity(val event: ActivityEvent) : JourneyEntry() {
        override val at: String? get() = event.at
        override val key: String get() = "a:" + event.id
    }
    data class Payment(val evidence: PaymentEvidence, val index: Int) : JourneyEntry() {
        override val at: String? get() = evidence.at
        override val key: String get() = "p:$index"
    }
}

/** The events a viewer without order access still sees, under fixed words (the API strips free text). */
private val SAFE_LABELS: Map<String, String> = linkedMapOf(
    "intercept" to "Picked up by staff", "release" to "Released to Neema", "transfer" to "Transferred",
    "escalated" to "Escalated", "pause" to "Paused", "stage" to "Lead stage updated", "call" to "Call",
    "customer_state" to "Customer status updated", "commitment" to "Commitment updated",
    "geography" to "Location updated", "promise" to "Follow-up commitment", "deal" to "Deal updated",
    "checkin_planned" to "Check-in planned", "checkin_sent" to "Check-in sent", "checkin_vetoed" to "Check-in vetoed",
    "checkin_failed" to "Check-in failed", "checkin_needs_approval" to "Check-in awaiting approval",
)

private val ENQUIRY_REF = Regex("^ENQ-[0-9A-F]{16}$")
private val CONVERSATION_ID = Regex("^[0-9a-fA-F-]{36}$")

/**
 * The ledger covers the customer; the conversation itself holds the transcript.
 * Chat flags and Neema's technical steps are left out. Without order access only
 * the safe kinds remain, relabelled, plus a website enquiry's reference and its
 * source chat — never an order, an amount or a Hub customer link. Sorted by
 * absolute time; an event with no readable time sorts first.
 */
fun journeyEntries(events: List<ActivityEvent>, evidence: List<PaymentEvidence>, ordersAllowed: Boolean = true): List<JourneyEntry> {
    var shown = events.filter { it.kind != "flag" && it.level != "technical" }
    var payments = evidence
    if (!ordersAllowed) {
        // Protect against stale data during a role change too.
        payments = emptyList()
        shown = shown.filter { it.kind in SAFE_LABELS }
            .map { ActivityEvent(id = it.id, at = it.at, kind = it.kind, label = SAFE_LABELS.getValue(it.kind)) } +
            shown.filter { it.kind == "website_handoff" }.map { e ->
                ActivityEvent(
                    id = e.id, at = e.at, kind = e.kind, label = "Website enquiry linked",
                    detail = e.detail?.takeIf { ENQUIRY_REF.matches(it) },
                    sourceConversationId = e.sourceConversationId?.takeIf { CONVERSATION_ID.matches(it) },
                )
            }
    }
    val rows = shown.map<ActivityEvent, JourneyEntry> { JourneyEntry.Activity(it) } +
        payments.mapIndexed { i, p -> JourneyEntry.Payment(p, i) }
    // A stable sort, as Array.prototype.sort is: equal times keep their order.
    return rows.sortedBy { evidenceMillis(it.at) ?: Long.MIN_VALUE }
}
