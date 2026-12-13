package ke.co.bethanyhouse.neema.feature.conversations

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.doubleOrNull
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

// What a non-plain message IS, in words a person reads — a port of
// apps/web/src/lib/messageKinds.ts (the dashboard half of
// services/inbound_kinds.py). The server stores, for every message that is
// not plain text/media, a small record (`meta`); this turns it into a view —
// pure data, no Compose — tested on its own (MessageKindsTest,
// TemplateSummaryTest). Rows written before the record existed are recognised
// from their old wording (legacyMeta).

internal data class MetaError(val code: String?, val title: String?)
internal data class MetaContact(val name: String?, val phones: List<String>, val org: String?)
internal data class MetaItem(val sku: String?, val qty: String?)

/** messages.meta, read field by field (free-form JSONB: one odd value never sinks the row). */
internal data class MessageMeta(
    val type: String? = null,
    val kind: String? = null,
    val cls: String? = null,
    /** A template name or record rode this message (any non-empty value counts, as on the web). */
    val hasTemplate: Boolean = false,
    val deliveryStatus: String? = null,
    val shadow: List<String> = emptyList(),
    val lat: Double? = null, val lng: Double? = null, val name: String? = null, val address: String? = null,
    val contacts: List<MetaContact> = emptyList(),
    val emoji: String? = null, val toText: String? = null,
    val fields: List<Pair<String, String>> = emptyList(),
    val items: List<MetaItem> = emptyList(),
    val count: Double? = null, val total: String? = null, val note: String? = null,
    val response: String? = null, val permanent: Boolean = false, val expiresAt: String? = null,
    val subtype: String? = null, val newWaId: String? = null,
    val label: String? = null, val advice: String? = null, val app: String? = null,
    /** null = absent; a value that is not a list is [errorsMalformed]. */
    val errors: List<MetaError>? = null,
    val errorsMalformed: Boolean = false,
    val photo: String? = null, val video: String? = null,
    /** Set by legacyMeta for rows stored before the record existed. */
    val legacy: Boolean = false,
) {
    companion object {
        /** null when the element is not an object (the web's `if (row.meta)`). */
        fun of(el: JsonElement?): MessageMeta? {
            val o = el as? JsonObject ?: return null
            fun str(k: String): String? = (o[k] as? JsonPrimitive)?.takeIf { it !is JsonNull }?.content?.takeIf { it.isNotEmpty() }
            fun textOnly(k: String): String? = (o[k] as? JsonPrimitive)?.takeIf { it.isString }?.content
            fun num(k: String): Double? = (o[k] as? JsonPrimitive)?.takeIf { !it.isString }?.doubleOrNull?.takeIf { it.isFinite() }
            val tpl = o["template"]
            val hasTemplate = when (tpl) {
                null, is JsonNull -> false
                is JsonPrimitive -> tpl.content.isNotEmpty() && tpl.content != "false" && tpl.content != "0"
                else -> true
            }
            val errs = o["errors"]
            val errors = when (errs) {
                null, is JsonNull -> null
                is JsonArray -> errs.map { e ->
                    val eo = e as? JsonObject
                    MetaError(
                        code = (eo?.get("code") as? JsonPrimitive)?.takeIf { it !is JsonNull }?.content?.takeIf { it.isNotEmpty() },
                        title = (eo?.get("title") as? JsonPrimitive)?.takeIf { it !is JsonNull }?.content?.takeIf { it.isNotEmpty() },
                    )
                }
                else -> emptyList()
            }
            return MessageMeta(
                type = str("type"), kind = str("kind"), cls = str("class"), hasTemplate = hasTemplate,
                deliveryStatus = ((o["delivery"] as? JsonObject)?.get("status") as? JsonPrimitive)?.takeIf { it.isString }?.content?.takeIf { it.isNotEmpty() },
                shadow = (o["shadow"] as? JsonArray).orEmpty().mapNotNull { (it as? JsonPrimitive)?.takeIf { p -> p !is JsonNull }?.content },
                lat = num("lat"), lng = num("lng"), name = str("name"), address = str("address"),
                contacts = (o["contacts"] as? JsonArray).orEmpty().mapNotNull { c ->
                    val co = c as? JsonObject ?: return@mapNotNull null
                    MetaContact(
                        name = (co["name"] as? JsonPrimitive)?.takeIf { it !is JsonNull }?.content?.takeIf { it.isNotEmpty() },
                        phones = (co["phones"] as? JsonArray).orEmpty().mapNotNull { (it as? JsonPrimitive)?.takeIf { p -> p !is JsonNull }?.content?.takeIf { s -> s.isNotEmpty() } },
                        org = (co["org"] as? JsonPrimitive)?.takeIf { it !is JsonNull }?.content?.takeIf { it.isNotEmpty() },
                    )
                },
                emoji = textOnly("emoji"), toText = textOnly("to_text"),
                fields = (o["fields"] as? JsonObject)?.mapNotNull { (k, v) -> (v as? JsonPrimitive)?.takeIf { it !is JsonNull }?.let { k to it.content } }.orEmpty(),
                items = (o["items"] as? JsonArray).orEmpty().map { i ->
                    val io = i as? JsonObject
                    MetaItem(
                        sku = (io?.get("sku") as? JsonPrimitive)?.takeIf { it !is JsonNull }?.content?.takeIf { it.isNotEmpty() },
                        qty = (io?.get("qty") as? JsonPrimitive)?.takeIf { it !is JsonNull }?.content,
                    )
                },
                count = num("count"), total = str("total"), note = str("note"),
                response = str("response"), permanent = (o["permanent"] as? JsonPrimitive)?.booleanOrNull == true,
                expiresAt = str("expires_at"),
                subtype = str("subtype"), newWaId = str("new_wa_id"),
                label = (o["label"] as? JsonPrimitive)?.takeIf { it !is JsonNull }?.content,
                advice = str("advice"), app = str("app"),
                errors = errors, errorsMalformed = errs != null && errs !is JsonNull && errs !is JsonArray,
                photo = str("photo"), video = str("video"),
                legacy = (o["legacy"] as? JsonPrimitive)?.booleanOrNull == true,
            )
        }
    }
}

internal enum class KindTone { Neutral, Info, Good, Warn, Muted }

internal data class KindLink(val href: String, val label: String)

internal data class KindView(
    /** One glyph, decorative (the words carry the meaning). */
    val icon: String,
    val title: String,
    /** Secondary lines, each already in words. */
    val lines: List<String>,
    val tone: KindTone,
    /** Render as a centred event pill (not something the customer "said"). */
    val centred: Boolean,
    val link: KindLink? = null,
    /** Small print for the team — Meta's type / error, never the payload. */
    val details: String? = null,
)

/** An unprompted outbound's quiet tag: "WhatsApp template", "follow-up", Meta's delivery status. */
internal data class OutreachBadge(val label: String, val warn: Boolean, val detail: String? = null)

/** A WhatsApp template stored as its slots (templates.Template.render) — never reconstructed. */
internal data class TemplateSummary(
    val template: String,
    val name: String,
    val fieldOrder: String?,
    val recipient: String?,
    val order: String?,
    val status: String?,
    val receipt: String?,
)

internal object MessageKinds {
    private const val APP_DEFAULT = "WhatsApp"
    private const val GENERIC_ADVICE = "You can ask them to send it as a photo or text."

    private fun article(s: String) = if (s.firstOrNull()?.lowercaseChar() in setOf('a', 'e', 'i', 'o', 'u')) "an" else "a"

    /** A JS number as JS prints it: 3, not 3.0. */
    private fun jsNum(d: Double): String = if (d == Math.floor(d) && !d.isInfinite() && kotlin.math.abs(d) < 1e15) d.toLong().toString() else d.toString()

    /** A map link built ONLY from the coordinates (never a URL the sender chose). */
    fun mapsHref(lat: Double?, lng: Double?): String? {
        if (lat == null || lng == null || !lat.isFinite() || !lng.isFinite() || kotlin.math.abs(lat) > 90 || kotlin.math.abs(lng) > 180) return null
        return "https://www.google.com/maps/search/?api=1&query=${jsNum(lat)},${jsNum(lng)}"
    }

    /** "type “unsupported” · 131051 Message type unknown" — the team's small print. */
    fun detailsLine(meta: MessageMeta): String? {
        val bits = ArrayList<String>()
        if (meta.type != null && meta.type != "unknown") bits += "type “${meta.type}”"
        for (e in meta.errors.orEmpty()) {
            val t = listOfNotNull(e.code, e.title).filter { it.isNotEmpty() }.joinToString(" ")
            if (t.isNotEmpty()) bits += t
        }
        return if (bits.isEmpty()) null else bits.joinToString(" · ")
    }

    private val OLD_NATIVE = Regex("⚠️ Sent a message we can't display here \\(([^)]*) type\\) — ask them to resend as text\\.?")
    private val OLD_MESSENGER = Regex("⚠️ Sent a message we can't display here — ask them to resend as text\\.?")

    /** A record for a row stored before records existed — or null for an ordinary message. */
    fun legacyMeta(text: String?, hasMedia: Boolean): MessageMeta? {
        val t = text.orEmpty().trim()
        OLD_NATIVE.matchEntire(t)?.let { m ->
            val type = m.groupValues[1].trim()
            return MessageMeta(kind = "unsupported", type = type.takeIf { it.isNotEmpty() && it != "unknown" }, legacy = true)
        }
        if (OLD_MESSENGER.matches(t) || t == "[unsupported message]") return MessageMeta(kind = "unsupported", legacy = true)
        if (t.isEmpty() && !hasMedia) return MessageMeta(kind = "unsupported", legacy = true)
        return null
    }

    private val UNSUPPORTED_LABEL = mapOf(
        "unsupported" to "", "unknown" to "", "view_once" to "view-once photo or video", "poll" to "poll",
        "poll_creation" to "poll", "video_note" to "video note (a round video message)", "event" to "event invitation",
        "ephemeral" to "disappearing message", "request_welcome" to "", "system" to "",
    )

    fun unsupportedTitle(meta: MessageMeta): String {
        val app = meta.app ?: APP_DEFAULT
        val raw = meta.label ?: when {
            meta.subtype != null -> UNSUPPORTED_LABEL[meta.subtype] ?: meta.subtype.replace('_', ' ')
            meta.type != null -> UNSUPPORTED_LABEL[meta.type] ?: meta.type.replace('_', ' ')
            else -> ""
        }
        val label = raw.trim()
        return if (label.isNotEmpty() && label != "message") "Sent something $app doesn't let us show here — ${article(label)} $label."
        else "Sent something $app doesn't let us show here."
    }

    private fun fmtExpiry(v: String?): String? {
        val n = v?.toDoubleOrNull()?.takeIf { it.isFinite() } ?: return null
        val ms = if (n < 1e12) n * 1000 else n
        return runCatching { SimpleDateFormat("d MMM", Locale.ENGLISH).format(Date(ms.toLong())) }.getOrNull()
    }

    private fun isWhatsApp(meta: MessageMeta) = meta.app == null || meta.app == "WhatsApp"

    /** The card for a record, or null when the row should render as plain text. */
    fun kindView(meta: MessageMeta?): KindView? {
        if (meta == null) return null
        val kind = meta.kind ?: return null
        return when (kind) {
            "location" -> {
                val href = mapsHref(meta.lat, meta.lng)
                val place = listOfNotNull(meta.name, meta.address).joinToString(" · ")
                KindView(
                    "📍", "Shared a location",
                    if (place.isNotEmpty()) listOf(place) else if (meta.lat != null && meta.lng != null) listOf("${jsNum(meta.lat)}, ${jsNum(meta.lng)}") else emptyList(),
                    KindTone.Info, false, link = href?.let { KindLink(it, "Open map") },
                )
            }
            "contacts" -> {
                val cs = meta.contacts.filter { it.name != null || it.phones.isNotEmpty() }
                val title = if (cs.size > 1) "Shared ${cs.size} contacts" else "Shared a contact"
                val lines = cs.take(5).map { c -> listOfNotNull(c.name, c.phones.joinToString(", ").ifEmpty { null }, c.org).joinToString(" · ") }
                KindView("👤", title, lines.ifEmpty { listOf("A contact card") }, KindTone.Info, false)
            }
            "reaction" -> {
                val emoji = meta.emoji.orEmpty().trim()
                val to = meta.toText.orEmpty().trim()
                val quoted = if (to.isNotEmpty()) "“${if (to.length > 80) to.take(79) + "…" else to}”" else "your message"
                if (emoji.isNotEmpty()) KindView("↩︎", "Reacted $emoji to $quoted", emptyList(), KindTone.Neutral, false)
                else KindView("↩︎", "Removed their reaction" + (if (to.isNotEmpty()) " to $quoted" else ""), emptyList(), KindTone.Muted, false)
            }
            "call_permission" -> {
                val exp = fmtExpiry(meta.expiresAt)
                when (meta.response) {
                    "accept" -> KindView(
                        "✅", if (meta.permanent) "Allowed WhatsApp calls — permanently" else "Allowed WhatsApp calls",
                        if (!meta.permanent && exp != null) listOf("Until $exp") else emptyList(), KindTone.Good, true,
                    )
                    "reject" -> KindView("🚫", "Declined WhatsApp calls", emptyList(), KindTone.Warn, true)
                    else -> KindView("📞", "Answered the call request", emptyList(), KindTone.Neutral, true)
                }
            }
            "system" -> when (meta.subtype) {
                "user_changed_number", "customer_changed_number" -> KindView(
                    "📱", "Changed their WhatsApp number",
                    meta.newWaId?.let { listOf("New number: +${it.removePrefix("+")}") } ?: emptyList(), KindTone.Info, true,
                )
                "customer_identity_changed", "user_identity_changed" ->
                    KindView("🔐", "Their WhatsApp security code changed", emptyList(), KindTone.Muted, true)
                else -> KindView("ℹ️", "WhatsApp sent a notice about this chat", emptyList(), KindTone.Muted, true, details = detailsLine(meta))
            }
            "welcome" -> KindView("👋", "Opened a chat with us for the first time", emptyList(), KindTone.Info, true)
            "form" -> KindView(
                "📝", if (meta.name != null && meta.name != "flow") "Submitted a form — ${meta.name}" else "Submitted a form",
                meta.fields.take(8).map { (k, v) -> "${k.replace('_', ' ')}: $v" }, KindTone.Info, false,
            )
            "order" -> {
                val n = meta.count ?: meta.items.sumOf { i -> i.qty?.toDoubleOrNull()?.takeIf { it != 0.0 && it.isFinite() } ?: 1.0 }
                val lines = meta.items.take(6).map { i -> "${i.sku ?: "item"} × ${i.qty ?: "1"}" }.toMutableList()
                if (meta.items.size > 6) lines += "+${meta.items.size - 6} more"
                if (meta.note != null) lines += "Note: “${meta.note}”"
                KindView(
                    "🛒", "Sent a cart — ${jsNum(n)} item${if (n == 1.0) "" else "s"}${meta.total?.let { " · $it" } ?: ""}",
                    lines, KindTone.Info, false,
                )
            }
            "deleted" -> KindView("🗑️", "Deleted a message", emptyList(), KindTone.Muted, false)
            "edited" -> KindView(
                "✏️", "Edited an earlier message",
                listOf("WhatsApp doesn't share the new wording with businesses — the original is what we have."), KindTone.Muted, false,
            )
            "comment_media" -> KindView(
                if (meta.video != null) "🎥" else "📷",
                when {
                    meta.video != null -> "Commented with a video"
                    meta.photo != null -> "Commented with a photo or sticker"
                    else -> "Commented without words"
                },
                emptyList(), KindTone.Neutral, false,
                link = meta.photo?.takeIf { it.startsWith("https://") }?.let { KindLink(it, "View the comment's image") },
            )
            "call_notice" -> KindView("📞", "WhatsApp sent a notice about a call", emptyList(), KindTone.Neutral, true, details = detailsLine(meta))
            "story_mention" -> KindView("📸", "Mentioned us in their story", emptyList(), KindTone.Info, false)
            "unsupported" -> {
                // WhatsApp delivers the album marker separately, even before any
                // photos arrive. Error 131051 on its own says nothing about albums.
                val marker = meta.subtype ?: meta.type ?: ""
                val errorsAllUnknownType = meta.errors == null && !meta.errorsMalformed ||
                    (!meta.errorsMalformed && meta.errors!!.all { it.code == "131051" })
                if (isWhatsApp(meta) && marker in setOf("album", "media_album", "image_album") && errorsAllUnknownType) {
                    return KindView("📷", "Photo album · Photos arrive separately", emptyList(), KindTone.Neutral, true)
                }
                if (!meta.legacy && meta.subtype == null && (meta.label.isNullOrEmpty() || meta.label == "message") &&
                    meta.type == "unsupported" && isWhatsApp(meta)) {
                    return KindView(
                        "💬", "WhatsApp message unavailable",
                        listOf("WhatsApp didn’t include the content. Ask for a photo or text if needed."),
                        KindTone.Neutral, false, details = detailsLine(meta),
                    )
                }
                val advice = meta.advice ?: GENERIC_ADVICE
                KindView(
                    "💬", unsupportedTitle(meta),
                    if (meta.legacy && meta.type == null) listOf("This came in before we recorded message types.", advice) else listOf(advice),
                    KindTone.Neutral, false, details = detailsLine(meta),
                )
            }
            else -> null
        }
    }

    /**
     * The view for one thread row: its record, else a legacy reading of its
     * text. Only a CUSTOMER's row can be "something WhatsApp won't show us" —
     * an empty row on our side is ours, and says so plainly.
     */
    fun viewForRow(text: String?, mediaType: String?, meta: MessageMeta?, direction: String?): KindView? {
        if (meta != null) return kindView(meta)
        if (direction == "outbound") {
            return if (text.orEmpty().trim().isNotEmpty() || mediaType != null) null
            else KindView("·", "(empty message)", emptyList(), KindTone.Muted, false)
        }
        return kindView(legacyMeta(text, mediaType != null))
    }

    // ── WhatsApp templates and unprompted outbound rows ──────────────────────

    // matchEntire: no anchors, so a trailing line break never sneaks past `$`.
    private val TEMPLATE = Regex("(?U)\\[WhatsApp template «([a-zA-Z0-9_]+)» sent\\] first_name: ([^\\s·]+)(?: · order_number: ([^·\\r\\n]+) · status: (.+))?")
    private val RECEIPT = Regex("(.+?)\\. Receipt: (https://neema\\.bethanyhouse\\.co\\.ke/api/r/[A-HJ-NP-Z2-9]{6}(?:[A-HJ-NP-Z2-9]{4})?)")
    private val PAYMENT_UPDATE = Regex("(Payment received — thank you!) (Production begins)\\.?")

    /**
     * templates.Template.render stores these slots when there is no copy of
     * the approved WhatsApp body. Never reconstruct a customer message or a Hub verdict.
     */
    fun templateSummary(text: String?, direction: String?): TemplateSummary? {
        if (direction != "outbound" || text.isNullOrEmpty()) return null
        val m = TEMPLATE.matchEntire(text) ?: return null
        val template = m.groupValues[1]
        val name = m.groupValues[2]
        val order = m.groups[3]?.value
        val status = m.groups[4]?.value
        // Only Neema's exact, short order links (and the collision fallback) become actions.
        val receipt = status?.let { RECEIPT.matchEntire(it) }
        val body = if (receipt != null) receipt.groupValues[1] + "." else status
        return TemplateSummary(
            template = template, name = name, fieldOrder = order,
            recipient = if (name == "there") null else name,
            order = order?.takeIf { it != "your order" },
            status = body?.takeIf { it.isNotEmpty() }?.let { it.substring(0, 1).uppercase() + it.substring(1) },
            receipt = receipt?.groupValues?.get(2),
        )
    }

    /** Only the known two-part Hub update splits; free-form status text stays intact. */
    fun paymentUpdateLines(status: String?): List<String>? =
        status?.let { PAYMENT_UPDATE.matchEntire(it) }?.let { listOf(it.groupValues[1], it.groupValues[2]) }

    /** What a quote of a template row shows: the facts, never the raw slot record. */
    fun templatePreview(text: String?, direction: String?): String? {
        val s = templateSummary(text, direction) ?: return text
        return listOfNotNull(s.order, s.status ?: "WhatsApp template", s.receipt?.let { "Receipt" }).joinToString(" · ")
    }

    private val CLASS_WORD = mapOf("routine" to "follow-up", "promise" to "check-in", "transactional" to "reminder", "answer" to "team answer")

    fun outreachBadge(meta: MessageMeta?, summary: Boolean = false): OutreachBadge? {
        if (meta == null) return null
        val isOutreach = meta.kind == "outreach" || meta.kind == "template"
        val delivery = meta.deliveryStatus
        if (!isOutreach && delivery == null && !meta.hasTemplate) return null
        val parts = ArrayList<String>()
        if (!summary) {
            if (meta.hasTemplate || meta.kind == "template") parts += "WhatsApp template"
            else if (isOutreach) parts += CLASS_WORD[meta.cls ?: ""] ?: "unprompted"
        }
        when (delivery) {
            null -> Unit
            "unknown" -> parts += "delivery unknown — check before resending"
            "failed" -> parts += "not delivered"
            else -> parts += delivery
        }
        val shadow = meta.shadow.firstOrNull()?.let { "shadow: would have $it" }
        if (parts.isEmpty() && shadow == null) return null
        return OutreachBadge(parts.joinToString(" · "), warn = delivery == "unknown" || delivery == "failed", detail = shadow)
    }
}
