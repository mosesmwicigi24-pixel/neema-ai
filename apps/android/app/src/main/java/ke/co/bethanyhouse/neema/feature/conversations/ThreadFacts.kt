package ke.co.bethanyhouse.neema.feature.conversations

import ke.co.bethanyhouse.neema.core.model.Conversation
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.doubleOrNull
import java.util.Locale

// The open thread's header facts — the chat-header half of
// apps/web/src/lib/customerFacts.ts and SunriseInbox.tsx (ThreadIdentity,
// CustomerFacts, SalesSummary), as pure data so it is testable on its own
// (ThreadFactsTest). Namespaced so the inbox list's own port never collides.

// `Handling` (who is answering: You / a first name / Neema / Unassigned /
// Paused) is shared with the inbox list — see Sunrise.kt.

/** A Facebook comment's private Messenger reply (admin.py `private_reply`), as the staff see it. */
internal data class PrivateReply(
    val commentId: String,
    val text: String,
    /** "accepted" | "failed" | "unknown" */
    val status: String,
    val translation: String?,
    val messengerConversationId: String?,
    val threadUrl: String?,
    val pageInboxUrl: String?,
) {
    val statusLabel: String get() = when (status) {
        "accepted" -> "Accepted by Messenger"
        "failed" -> "Send failed"
        else -> "Send unconfirmed"
    }

    companion object {
        fun of(el: JsonElement?): PrivateReply? {
            val o = el as? JsonObject ?: return null
            fun s(k: String) = (o[k] as? JsonPrimitive)?.takeIf { it !is JsonNull }?.content?.takeIf { it.isNotEmpty() }
            val id = s("comment_id") ?: return null
            return PrivateReply(
                commentId = id, text = s("text").orEmpty(),
                status = s("status")?.takeIf { it == "accepted" || it == "failed" } ?: "unknown",
                translation = s("translation"), messengerConversationId = s("messenger_conversation_id"),
                // Only web links leave the app.
                threadUrl = s("thread_url")?.takeIf { it.startsWith("https://") },
                pageInboxUrl = s("page_inbox_url")?.takeIf { it.startsWith("https://") },
            )
        }
    }
}

/** GET /admin/conversations/{id}/glance: the lead score and verified money collected. */
internal data class CustomerGlance(val leadScore: Int?, val collected: List<Collected>, val purchases: List<Purchase>? = null) {
    data class Collected(val currency: String, val amount: Double, val orders: Int)
    data class Purchase(val number: String?, val at: String?, val amount: Double, val currency: String)

    companion object {
        /** null for the server's `null` (no existing profile to read). */
        fun of(el: JsonElement?): CustomerGlance? {
            val o = el as? JsonObject ?: return null
            val score = (o["lead_score"] as? JsonPrimitive)?.takeIf { !it.isString }?.doubleOrNull?.takeIf { it.isFinite() }?.toInt()
            val money = (o["collected"] as? JsonArray).orEmpty().mapNotNull { m ->
                val mo = m as? JsonObject ?: return@mapNotNull null
                val cur = (mo["currency"] as? JsonPrimitive)?.takeIf { it.isString }?.content ?: return@mapNotNull null
                val amount = (mo["amount"] as? JsonPrimitive)?.takeIf { !it.isString }?.doubleOrNull ?: return@mapNotNull null
                val orders = (mo["orders"] as? JsonPrimitive)?.takeIf { !it.isString }?.doubleOrNull?.toInt() ?: 0
                Collected(cur, amount, orders)
            }
            val purchases = (o["purchases"] as? JsonArray)?.mapNotNull { value ->
                val row = value as? JsonObject ?: return@mapNotNull null
                val amount = (row["amount"] as? JsonPrimitive)?.doubleOrNull ?: return@mapNotNull null
                val currency = (row["currency"] as? JsonPrimitive)?.takeIf { it.isString }?.content ?: return@mapNotNull null
                Purchase((row["number"] as? JsonPrimitive)?.takeIf { it.isString }?.content,
                    (row["at"] as? JsonPrimitive)?.takeIf { it.isString }?.content, amount, currency)
            }
            return CustomerGlance(score, money, purchases)
        }
    }
}

internal object ThreadFacts {
    fun handling(c: Conversation, agent: String?): Handling = when {
        c.interceptMode == "paused" -> Handling("Paused", mine = false, assigned = false)
        c.interceptMode == "ai" -> Handling("Neema", mine = false, assigned = true)
        c.assignedAgentId == null -> Handling("Unassigned", mine = false, assigned = false)
        else -> {
            val mine = c.assignedAgentId == agent
            val first = c.assignedAgentName?.trim()?.split(Regex("\\s+"))?.firstOrNull()?.takeIf { it.isNotEmpty() }
            Handling(if (mine) "You" else first ?: "Agent", mine = mine, assigned = true)
        }
    }

    private val PHONE = Regex("\\+?[1-9]\\d{6,14}")

    /** Never turn a numeric Messenger/Instagram handle into a phone number. */
    fun chatNumber(channel: String?, waId: String?): String {
        val v = waId?.trim().orEmpty()
        return if (channel == "whatsapp" && PHONE.matches(v)) v else ""
    }

    /**
     * A linked channel may have the only saved stage. Never borrow from a
     * different customer, or choose a stage by channel order when linked
     * records disagree ("Check stage").
     */
    fun withLeadStage(c: Conversation, rows: Collection<Conversation>): Conversation {
        if (!c.leadStage.isNullOrEmpty() || c.personId == null) return c
        var known: String? = null
        for (row in rows) {
            if (row.personId != c.personId || row.leadStage.isNullOrEmpty()) continue
            if (known != null && known != row.leadStage) return c.copy(leadStage = "Check stage")
            known = row.leadStage
        }
        return if (known != null) c.copy(leadStage = known) else c
    }

    /** The CRM starts unstaged leads at New. */
    fun stage(c: Conversation): String = c.leadStage?.trim()?.takeIf { it.isNotEmpty() } ?: "new"

    /** "negotiation" → "Negotiation", "check stage" → "Check Stage" (CSS capitalize). */
    fun stageLabel(stage: String): String =
        stage.replace('_', ' ').split(' ').joinToString(" ") { w -> w.replaceFirstChar { it.uppercaseChar() } }

    private fun validIso(iso: String?): String? = iso?.trim()?.uppercase()?.takeIf { Regex("[A-Z]{2}").matches(it) }

    /** The flag emoji for a two-letter country code, or null. */
    fun flag(iso: String?): String? = validIso(iso)?.let { code ->
        buildString { code.forEach { ch -> appendCodePoint(127397 + ch.code) } }
    }

    /** The country's English name from its code, else the stored country words. */
    fun country(iso: String?, fallback: String?): String? {
        val code = validIso(iso)
        val name = code?.let { Locale("", it).getDisplayCountry(Locale.ENGLISH).takeIf { n -> n.isNotBlank() && n != it } }
        return name ?: fallback?.trim()?.takeIf { it.isNotEmpty() }
    }

    /** The phone line only when the name is not that same number again. */
    fun phoneIsName(name: String, phone: String): Boolean =
        phone.isNotEmpty() && name.filter { it.isDigit() } == phone.filter { it.isDigit() } && name.none { it.isLetter() }

    /** Money the summary may show: a real ISO currency and a positive amount. */
    fun money(g: CustomerGlance): List<CustomerGlance.Collected> =
        g.collected.filter { Regex("[A-Z]{3}").matches(it.currency) && it.amount.isFinite() && it.amount > 0 }

    /** en-KE grouping, at most two decimals: 12,000 / 1,250.5. */
    fun amount(v: Double): String {
        val f = java.text.DecimalFormat("#,##0.##", java.text.DecimalFormatSymbols(Locale.ENGLISH))
        return f.format(v)
    }

    /**
     * The same receipt can come with the source comment and with its public
     * reply, even on different pages: it shows once, under the public reply
     * when that is loaded, else under the comment.
     */
    fun privateReplyAnchors(items: List<Pair<ThreadMsg, PrivateReply?>>): Map<String, String> {
        val anchors = HashMap<String, String>()
        for ((m, r) in items) {
            if (r == null) continue
            if (m.direction == "outbound" || r.commentId !in anchors) anchors[r.commentId] = m.id
        }
        return anchors
    }
}
