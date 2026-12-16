package ke.co.bethanyhouse.neema.feature.conversations

import ke.co.bethanyhouse.neema.core.api.InboxQuery
import ke.co.bethanyhouse.neema.core.model.Conversation
import ke.co.bethanyhouse.neema.core.model.InboxSummary

/**
 * The Sunrise staff inbox's rules (apps/web SunriseInbox.tsx, ConversationsView.tsx
 * and lib/customerFacts.ts), free of Compose so they are unit tested on the JVM.
 */

/** One of the inbox's visible queues: the web's `tabs` table, in order. */
internal data class SunriseQueue(val key: String, val short: String, val label: String, val hint: String)

internal object Sunrise {
    val QUEUES = listOf(
        SunriseQueue("all", "Chats", "Chats", "All chats, everyone"),
        SunriseQueue("returning", "Repeat", "Repeat customers", "Previous Hub buyers · read and unread chats"),
        SunriseQueue("attention", "Action", "Action needed", "Unread chats that need you and follow-ups due"),
        SunriseQueue("pending", "Pending", "Pending payment confirmation", "Customer reported payment · awaiting Hub confirmation"),
        SunriseQueue("paid", "Paid", "Paid", "Payments confirmed in Hub"),
    )

    val MINE = SunriseQueue("yours", "Me", "Assigned to me", "Chats assigned to you")

    /** Who handles the chat — the segmented control. A second tap returns to "all". */
    val HANDLERS = listOf(
        Triple("ai", "Neema", "Handled by Neema"),
        Triple("yours", "Me", "Assigned to me"),
        Triple("team", "Team", "Assigned to another staff member"),
        Triple("waiting", "Wait", "In human mode, awaiting assignment"),
    )

    /** Queues that need inbox AND order access (the web's `allowed`). */
    private val GATED = setOf("returning", "pending", "paid")

    fun visibleQueues(canSeePayments: Boolean, deskAvailable: Boolean, includeMine: Boolean = false): List<SunriseQueue> =
        (if (includeMine) QUEUES.take(1) + MINE + QUEUES.drop(1) else QUEUES).filter {
        when {
            it.key == "returning" -> canSeePayments
            it.key in GATED -> canSeePayments && deskAvailable
            else -> true
        }
    }

    /** The queue the server filters show: Repeat is `tab=returning`, Action is `queue=attention`. */
    fun queueOf(f: InboxQuery): String = when {
        f.tab == "returning" -> "returning"
        f.queue == "attention" -> "attention"
        else -> "all"
    }

    /** The handler filter the segmented control shows: Neema is mode=ai, the rest are `owner`. */
    fun handlerOf(f: InboxQuery): String = if (f.mode == "ai" && f.owner == "all") "ai" else f.owner

    /**
     * The filters for [queue]. A different queue (or Chats again) starts clean:
     * no handler, mode, tag, channel or search — ConversationsView `choose`.
     */
    fun chooseQueue(f: InboxQuery, queue: String): InboxQuery {
        val fresh = queue != queueOf(f) || queue == "all"
        val base = if (fresh) InboxQuery() else f
        return when (queue) {
            "yours" -> base.copy(tab = "all", queue = "all", owner = "yours")
            "returning" -> base.copy(tab = "returning", queue = "all")
            "attention" -> base.copy(tab = "all", queue = "attention")
            else -> base.copy(tab = "all", queue = "all")
        }
    }

    /** Tapping a handler: Neema means mode=ai; Me/Team/Wait are the server's `owner`. */
    fun chooseHandler(f: InboxQuery, handler: String): InboxQuery {
        val next = if (handlerOf(f) == handler) "all" else handler
        return f.copy(owner = if (next == "ai") "all" else next, mode = if (next == "ai") "ai" else "all")
    }

    /** A queue's count as its tab shows it: "–" while unknown, "999+" past 999, "N+" for a partial paid list. */
    fun countLabel(n: Int?, more: Boolean = false): String = when {
        n == null -> "–"
        n > 999 -> "999+"
        more -> "$n+"
        else -> "$n"
    }

    /** The server's count for a list queue (null until it answers, or from a server that doesn't count it). */
    fun countOf(queue: String, s: InboxSummary?): Int? = when (queue) {
        "all" -> s?.total
        "yours" -> s?.yours
        "returning" -> s?.returning
        "attention" -> s?.attention
        else -> null
    }

    /**
     * The client's own check of one conversation against the current filters —
     * filteredConvs. The server pages decide WHO is listed; this shows each
     * person's qualifying threads (and keeps a stale row from lingering).
     */
    fun matches(c: Conversation, f: InboxQuery, me: String?, summary: InboxSummary?): Boolean {
        if (f.channel != "all" && c.channel != f.channel) return false
        if (f.tag != null && f.tag !in c.tags) return false
        if (f.mode != "all" && c.interceptMode != f.mode) return false
        val held = c.interceptMode == "human"
        when (f.tab) {
            "unread" -> if (c.unread <= 0) return false
            "read" -> if (c.unread > 0) return false
            "human" -> if (!held) return false
            "yours" -> if (!held || c.assignedAgentId != me) return false
        }
        if (f.owner != "all" && !held) return false
        when (f.owner) {
            "yours" -> if (c.assignedAgentId != me) return false
            "team" -> if (c.assignedAgentId == null || c.assignedAgentId == me) return false
            "waiting" -> if (c.assignedAgentId != null) return false
        }
        if (f.queue == "attention") {
            // An older server ignores `queue`: show nothing rather than everything.
            if (summary != null && summary.attention == null) return false
            // A read can clear a request for help while a follow-up stays due.
            val needsReply = c.unread > 0 && held && (c.assignedAgentId == null || c.assignedAgentId == me)
            if (!needsReply && !c.followUpDue) return false
        }
        return true
    }

    /** What they last said about buying, in the row's words (lib/messageKinds CUSTOMER_STATE_WORD). */
    val CUSTOMER_STATE_WORD = mapOf(
        "needs_time" to "asked for time", "comparing" to "comparing prices", "consulting" to "consulting someone",
        "paid_claim" to "says they paid", "ready" to "ready to buy", "complaint" to "complaint", "stop" to "opted out",
    )
}

/** Who handles a chat, as the inbox says it (customerFacts.ts handlingLabel). */
internal data class Handling(val label: String, val mine: Boolean, val assigned: Boolean)

internal object CustomerFacts {
    fun handlingLabel(c: Conversation, agent: String?): Handling = when {
        c.interceptMode == "paused" -> Handling("Paused", mine = false, assigned = false)
        c.interceptMode == "ai" -> Handling("Neema", mine = false, assigned = true)
        c.assignedAgentId.isNullOrEmpty() -> Handling("Unassigned", mine = false, assigned = false)
        else -> {
            val mine = c.assignedAgentId == agent
            val first = c.assignedAgentName?.trim()?.split(Regex("\\s+"))?.firstOrNull().orEmpty()
            Handling(if (mine) "You" else first.ifEmpty { "Agent" }, mine, assigned = true)
        }
    }

    private val PHONE = Regex("^\\+?[1-9]\\d{6,14}$")

    /** Never turn a numeric Messenger/Instagram handle into a phone number. */
    fun chatNumber(channel: String, waId: String?): String {
        val v = waId?.trim().orEmpty()
        return if (channel == "whatsapp" && PHONE.matches(v)) v else ""
    }

    /**
     * A linked channel may hold the only saved stage. Never borrow from a
     * different customer, nor pick one by channel order when linked records
     * disagree ("Check stage").
     */
    fun withLeadStage(c: Conversation, rows: Iterable<Conversation>): Conversation {
        if (!c.leadStage.isNullOrEmpty() || c.personId.isNullOrEmpty()) return c
        var known: String? = null
        for (row in rows) {
            if (row.personId != c.personId || row.leadStage.isNullOrEmpty()) continue
            if (known != null && known != row.leadStage) return c.copy(leadStage = "Check stage")
            known = row.leadStage
        }
        return if (known != null) c.copy(leadStage = known) else c
    }

    /** The CRM starts unstaged leads at New. */
    fun stageOf(c: Conversation): String = c.leadStage?.trim()?.ifEmpty { null } ?: "new"

    /** "negotiation" → "Negotiation", "closed_won" → "Closed won" (the web capitalises and spaces it). */
    fun stageLabel(stage: String): String = stage.replace('_', ' ').replaceFirstChar { it.uppercase() }

    /** The regional-indicator flag for an ISO code, or null for anything that isn't one. */
    fun flagOf(iso: String?): String? {
        val code = iso?.trim()?.uppercase() ?: return null
        if (!Regex("^[A-Z]{2}$").matches(code)) return null
        return code.map { String(Character.toChars(127397 + it.code)) }.joinToString("")
    }
}
