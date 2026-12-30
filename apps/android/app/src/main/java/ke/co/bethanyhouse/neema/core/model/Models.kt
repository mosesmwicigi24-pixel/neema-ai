package ke.co.bethanyhouse.neema.core.model

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.builtins.MapSerializer
import kotlinx.serialization.builtins.serializer
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.JsonTransformingSerializer
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

// Wire models: a 1:1 port of the interfaces in apps/web/src/lib/api.ts and
// apps/web/src/types/index.ts. Every field the web reads is here; unknown
// fields are ignored so a newer API never breaks an older app.

// ── Conversations ───────────────────────────────────────────────────────────

@Serializable
data class Conversation(
    val id: String,
    @SerialName("wa_id") val waId: String? = null,
    @SerialName("person_id") val personId: String? = null,
    @SerialName("external_id") val externalId: String? = null,
    /** "ai" | "human" | "paused" */
    @SerialName("intercept_mode") val interceptMode: String = "ai",
    @SerialName("lead_stage") val leadStage: String? = null,
    /** A follow-up Neema planned is due now (the Action queue). */
    @SerialName("follow_up_due") val followUpDue: Boolean = false,
    /** What they last said about buying: needs_time, comparing, consulting, paid_claim, … */
    @SerialName("customer_state") val customerState: String? = null,
    @SerialName("assigned_agent_id") val assignedAgentId: String? = null,
    @SerialName("assigned_agent_name") val assignedAgentName: String? = null,
    /** An open "please hand this chat over" ask (services/handover.py). */
    @SerialName("handover_request") val handoverRequest: HandoverRequest? = null,
    @SerialName("intercept_since") val interceptSince: String? = null,
    @SerialName("last_message_at") val lastMessageAt: String? = null,
    @SerialName("last_message_preview") val lastMessagePreview: String? = null,
    /** "open" | "closed" */
    val status: String = "open",
    @SerialName("created_at") val createdAt: String? = null,
    @SerialName("updated_at") val updatedAt: String? = null,
    val name: String? = null,
    @SerialName("avatar_url") val avatarUrl: String? = null,
    /** Paid hub orders for this customer — the repeat-buyer badge. */
    @SerialName("orders_count") val ordersCount: Int = 0,
    val channel: String = "whatsapp",
    val unread: Int = 0,
    val country: String? = null,
    @SerialName("country_iso") val countryIso: String? = null,
    @SerialName("flag_url") val flagUrl: String? = null,
    // Read straight from customer JSONB: may be null, a bare string, or hold non-strings.
    @Serializable(with = LenientStringListSerializer::class)
    val tags: List<String> = emptyList(),
) {
    /** Channel-native handle: wa_id for WhatsApp, PSID/IGSID otherwise. */
    val handle: String get() = externalId ?: waId ?: ""
    /** Sort key: when did this thread last move. */
    val recency: String get() = lastMessageAt ?: createdAt ?: ""
}

/** Someone asked the colleague holding a chat to hand it over (owner, 2026-11-04). */
@Serializable
data class HandoverRequest(
    val id: String,
    @SerialName("from_agent_id") val fromAgentId: String,
    @SerialName("from_agent_name") val fromAgentName: String = "A colleague",
    @SerialName("holder_agent_id") val holderAgentId: String? = null,
    val at: String? = null,
)

@Serializable
data class ConversationPage(
    val items: List<Conversation> = emptyList(),
    @SerialName("next_cursor") val nextCursor: String? = null,
)

@Serializable
data class InboxSummary(
    val unread: Int = 0,
    val human: Int = 0,
    val yours: Int = 0,
    @SerialName("unread_messages") val unreadMessages: Map<String, Int> = emptyMap(),
    /** Unread CHATS — inbox rows under "all", then per channel (the chips; owner,
     *  2026-11-04: "if there are 5 chats that are not open, it should say 5"). Null from an older server. */
    @SerialName("unread_chats") val unreadChats: Map<String, Int>? = null,
    @Serializable(with = LenientStringListSerializer::class)
    val tags: List<String> = emptyList(),
    /** The Sunrise queues' counts (null from an older server; returning null without order access). */
    val returning: Int? = null,
    val total: Int? = null,
    val needs: Int? = null,
    val due: Int? = null,
    val attention: Int? = null,
    val owners: InboxOwners? = null,
)

/** Human-held chats by who holds them (summary `owners`). */
@Serializable
data class InboxOwners(val human: Int = 0, val yours: Int = 0, val team: Int = 0)

@Serializable
data class CommentContext(
    @SerialName("post_id") val postId: String? = null,
    val title: String? = null,
    val permalink: String? = null,
    val thumb: String? = null,
    @SerialName("reply_to") val replyTo: String? = null,
)

@Serializable
data class ReplyTo(
    val id: String,
    val text: String? = null,
    val sender: String? = null,
    @SerialName("media_type") val mediaType: String? = null,
    @SerialName("media_url") val mediaUrl: String? = null,
)

/** One item of the merged thread: a chat message or an inline system event. */
@Serializable
data class Message(
    val id: String,
    /** "message" | "system_event" */
    val type: String = "message",
    /** "inbound" | "outbound" */
    val direction: String = "inbound",
    /** "user" | "ai" | "human_agent" */
    val sender: String = "user",
    val text: String = "",
    @SerialName("created_at") val createdAt: String = "",
    val isNote: Boolean = false,
    /** Team-facing English rendering of a foreign-language message. */
    val translation: String? = null,
    @SerialName("translated_from") val translatedFrom: String? = null,
    @SerialName("agent_name") val agentName: String? = null,
    @SerialName("event_kind") val eventKind: String? = null,
    @SerialName("event_reason") val eventReason: String? = null,
    @SerialName("media_type") val mediaType: String? = null,
    @SerialName("media_id") val mediaId: String? = null,
    @SerialName("media_url") val mediaUrl: String? = null,
    @SerialName("media_caption") val mediaCaption: String? = null,
    @SerialName("mime_type") val mimeType: String? = null,
    val filename: String? = null,
    @SerialName("comment_context") val commentContext: CommentContext? = null,
    @SerialName("reply_to") val replyTo: ReplyTo? = null,
    /** Local-only: an optimistic bubble not yet confirmed by the server. */
    val pending: Boolean = false,
    /** Local-only: the send failed. */
    val failed: Boolean = false,
) {
    val isSystemEvent: Boolean get() = type == "system_event"
    val isInbound: Boolean get() = direction == "inbound"
}

@Serializable
data class ActivityEvent(
    val id: String,
    val kind: String,
    val label: String,
    val detail: String? = null,
    val at: String? = null,
    // ── The customer journey (#439–#469, lib/api.ts ApiActivityEvent) ──
    /** The chat this event happened in, when it is another of the person's chats. */
    @SerialName("source_conversation_id") val sourceConversationId: String? = null,
    /** A verified website enquiry's Hub customer. */
    @Serializable(with = HubIdSerializer::class) @SerialName("hub_customer_id") val hubCustomerId: Long? = null,
    /** A Hub order of that customer. */
    @Serializable(with = HubIdSerializer::class) @SerialName("hub_order_id") val hubOrderId: Long? = null,
    @SerialName("hub_order_number") val hubOrderNumber: String? = null,
    /** "neema" when Neema did it. */
    val actor: String? = null,
    /** "customer" (what happened to them) or "technical" (how Neema got there). */
    val level: String? = null,
    /** A folded row: how many repeated steps it stands for. */
    val count: Int? = null,
    @SerialName("due_at") val dueAt: String? = null,
    @SerialName("source_message_id") val sourceMessageId: String? = null,
)

@Serializable
data class ConversationWindow(
    /** "open" | "human_agent" | "closed" | "n/a" */
    val mode: String = "n/a",
    val channel: String = "",
    @SerialName("last_inbound_at") val lastInboundAt: String? = null,
    @SerialName("expires_at") val expiresAt: String? = null,
    @SerialName("human_agent_until") val humanAgentUntil: String? = null,
    val reason: String? = null,
)

// ── Deals & planned actions ─────────────────────────────────────────────────

@Serializable
data class DealItem(val name: String? = null, val qty: Double? = null, val price: Double? = null)

@Serializable
data class NextAction(
    val kind: String? = null,
    val owner: String? = null,
    @SerialName("due_at") val dueAt: String? = null,
    val note: String? = null,
)

@Serializable
data class Deal(
    val id: String,
    @SerialName("conversation_id") val conversationId: String? = null,
    val customer: String = "",
    @SerialName("wa_id") val waId: String? = null,
    val channel: String? = null,
    val title: String? = null,
    val items: List<DealItem> = emptyList(),
    val stage: String = "",
    val blocking: String? = null,
    @SerialName("next_action") val nextAction: NextAction? = null,
    val guidance: String? = null,
    val status: String = "open",
    @SerialName("updated_at") val updatedAt: String? = null,
)

@Serializable
data class PlannedAction(
    val id: String,
    @SerialName("deal_id") val dealId: String? = null,
    @SerialName("conversation_id") val conversationId: String? = null,
    @SerialName("due_at") val dueAt: String? = null,
    val kind: String = "",
    val reason: String? = null,
    val draft: String? = null,
    val status: String = "pending",
    @SerialName("created_by") val createdBy: String = "",
)

// ── Settings ────────────────────────────────────────────────────────────────

@Serializable
data class Campaign(
    val name: String = "",
    val percent: Double = 0.0,
    /** "all" | "category" | "products" */
    val scope: String = "all",
    val categories: List<String> = emptyList(),
    val skus: List<String> = emptyList(),
    @SerialName("starts_on") val startsOn: String? = null,
    /** Inclusive last day, YYYY-MM-DD. */
    @SerialName("ends_on") val endsOn: String = "",
)

@Serializable
data class OfferSetting(
    val campaign: Campaign? = null,
    val running: Boolean = false,
    val says: String = "",
    @SerialName("max_percent") val maxPercent: Double = 0.0,
)

@Serializable
data class TranslationSetting(
    val enabled: Boolean = false,
    val default: Boolean = false,
    @SerialName("spend_30d_usd") val spend30dUsd: Double = 0.0,
    @SerialName("calls_30d") val calls30d: Int = 0,
)

// ── Agents & roles ──────────────────────────────────────────────────────────

@Serializable
data class Agent(
    val id: String,
    val name: String = "",
    val email: String = "",
    /** "admin" | "agent" | "readonly" | "supervisor" */
    val role: String = "agent",
    @SerialName("is_available") val isAvailable: Boolean = false,
    @SerialName("is_superuser") val isSuperuser: Boolean = false,
    @SerialName("active_convs") val activeConvs: Int = 0,
    @SerialName("avatar_url") val avatarUrl: String? = null,
    @SerialName("created_at") val createdAt: String? = null,
    @SerialName("last_seen_at") val lastSeenAt: String? = null,
    @SerialName("custom_role_id") val customRoleId: String? = null,
    @SerialName("custom_permissions") val customPermissions: List<String>? = null,
    @SerialName("role_name") val roleName: String? = null,
    @SerialName("role_color") val roleColor: String? = null,
    @SerialName("role_permissions") val rolePermissions: List<String>? = null,
) {
    /** mapAgent(): per-agent overrides, else the DB role's permissions. */
    val permissions: List<String> get() = customPermissions ?: rolePermissions ?: emptyList()
}

@Serializable
data class CustomRole(
    val id: String = "",
    val name: String = "",
    val description: String = "",
    val color: String = "#589b31",
    val permissions: List<String> = emptyList(),
    val protected: Boolean = false,
    @SerialName("created_at") val createdAt: String? = null,
)

// ── Catalog ─────────────────────────────────────────────────────────────────

@Serializable
data class CatalogVariant(
    @SerialName("variant_id") val variantId: Long? = null,
    val sku: String? = null,
    val name: String? = null,
    /** "<product> — <what tells it apart>" */
    val label: String? = null,
    @Serializable(with = VariantAttributesSerializer::class) val attributes: Map<String, String> = emptyMap(),
    @SerialName("price_kes") val priceKes: Double? = null,
    @SerialName("price_usd") val priceUsd: Double? = null,
)

@Serializable
data class CatalogItem(
    @SerialName("id") val rawId: String? = null,
    @SerialName("hub_product_id") val hubProductId: Long? = null,
    @SerialName("available_qty") val availableQty: Double? = null,
    val sku: String = "",
    val name: String = "",
    @Serializable(with = LenientStringListSerializer::class)
    val aliases: List<String> = emptyList(),
    val price: Double = 0.0,
    val unit: String? = null,
    @SerialName("category") val rawCategory: String? = null,
    @SerialName("category_icon") val categoryIcon: String? = null,
    @SerialName("category_color") val categoryColor: String? = null,
    val description: String? = null,
    @SerialName("in_stock") val inStock: Boolean = true,
    @SerialName("updated_at") val updatedAt: String? = null,
    @SerialName("image_url") val imageUrl: String? = null,
    @SerialName("thumbnail_url") val thumbnailUrl: String? = null,
    @SerialName("price_kes") val priceKes: Double? = null,
    @SerialName("price_usd") val priceUsd: Double? = null,
    @SerialName("product_type") val productType: String? = null,
    val variants: List<CatalogVariant> = emptyList(),
    @SerialName("price_min_kes") val priceMinKes: Double? = null,
    @SerialName("price_max_kes") val priceMaxKes: Double? = null,
) {
    /** Hub rows have no local id — a stable synthetic one (mapCatalogItem). */
    val id: String get() = rawId ?: (hubProductId?.toString() ?: sku)
    val category: String get() = rawCategory ?: "General"
    /** Hub-sourced rows are read-only here: edit them in the hub. */
    val isHub: Boolean get() = rawId == null && hubProductId != null
}

@Serializable
data class CreateCatalogPayload(
    val sku: String,
    val name: String,
    val price: Double,
    val unit: String? = null,
    val category: String? = null,
    val description: String? = null,
    val aliases: List<String>? = null,
    @SerialName("in_stock") val inStock: Boolean? = null,
)

@Serializable
data class PriceGap(
    val name: String = "",
    val category: String? = null,
    val kes: Double = 0.0,
    val usd: Double = 0.0,
    @SerialName("usd_expected") val usdExpected: Double = 0.0,
    val factor: Double? = null,
)

@Serializable
data class PerPieceRow(val name: String = "", val category: String? = null, val kes: Double? = null)

@Serializable
data class PriceAudit(
    @SerialName("currency_gaps") val currencyGaps: List<PriceGap> = emptyList(),
    @SerialName("per_piece") val perPiece: List<PerPieceRow> = emptyList(),
    val checked: Int = 0,
    val rate: Double = 0.0,
)

// ── Orders ──────────────────────────────────────────────────────────────────

@Serializable
data class OrderItem(
    val name: String = "",
    val qty: Double = 0.0,
    /** Unit price. */
    val unit: Double = 0.0,
    /** Line total. */
    val total: Double = 0.0,
    val sku: String? = null,
)

/**
 * `order_events.items` is free-form JSONB, and two writers disagree on its
 * shape. Orders Neema places itself (agent/tools.py confirm_order → the cart
 * lines of agent/tools.py add_to_cart) store
 * `{hub_product_id, name, sku, qty, unit_price, price_usd, prices, …}` — no
 * `unit` and no `total`; the hub bridge (routers/hub_bridge.py, items:
 * list[Any]) stores whatever it is sent, historically `{name, qty, unit,
 * total}`. The web reads only `unit`/`total`, so every order Neema placed
 * showed a blank price. Here each line is normalised before decoding: the
 * unit price comes from `unit`, else `unit_price`, else `price`; the quantity
 * from `qty`, else `quantity`; the total from `total`, else qty × unit.
 * Anything that isn't an object is dropped rather than failing the list.
 */
object OrderItemsSerializer : JsonTransformingSerializer<List<OrderItem>>(ListSerializer(OrderItem.serializer())) {
    private val leadingNumber = Regex("^-?\\d+(?:\\.\\d+)?")
    // Older rows can carry text quantities ("2 pcs"): read the leading number.
    private fun num(e: JsonElement?): Double? = (e as? JsonPrimitive)?.let { p ->
        if (p is JsonNull) null else p.content.trim().let { t -> t.toDoubleOrNull() ?: leadingNumber.find(t)?.value?.toDoubleOrNull() }
    }

    override fun transformDeserialize(element: JsonElement): JsonElement {
        val rows = element as? JsonArray ?: return JsonArray(emptyList())
        return JsonArray(rows.mapNotNull { row ->
            val o = row as? JsonObject ?: return@mapNotNull null
            val qty = num(o["qty"]) ?: num(o["quantity"]) ?: 0.0
            val unit = num(o["unit"]) ?: num(o["unit_price"]) ?: num(o["price"]) ?: 0.0
            val total = num(o["total"]) ?: (qty * unit)
            buildJsonObject {
                put("name", (o["name"] as? JsonPrimitive)?.takeIf { it !is JsonNull }?.content ?: "")
                put("qty", qty); put("unit", unit); put("total", total)
                (o["sku"] as? JsonPrimitive)?.takeIf { it !is JsonNull }?.content?.let { put("sku", it) }
            }
        })
    }
}

/**
 * A list of strings that tolerates what hand-edited JSONB really holds: null
 * (→ empty), a bare string (→ one item), and non-string entries (numbers are
 * kept as text, nulls and objects dropped). One odd row must never fail a list.
 */
object LenientStringListSerializer : JsonTransformingSerializer<List<String>>(ListSerializer(String.serializer())) {
    override fun transformDeserialize(element: JsonElement): JsonElement = when (element) {
        is JsonArray -> JsonArray(element.mapNotNull { e ->
            (e as? JsonPrimitive)?.takeIf { it !is JsonNull }?.content?.takeIf { it.isNotBlank() }?.let(::JsonPrimitive)
        })
        is JsonPrimitive -> if (element is JsonNull || element.content.isBlank()) JsonArray(emptyList()) else JsonArray(listOf(JsonPrimitive(element.content)))
        else -> JsonArray(emptyList())
    }
}

/**
 * Variant attributes come from the hub as `{"Size": "S", "Colour": "Gold"}`,
 * but a PHP empty map arrives as `[]`, and a value can be a number or null.
 * Read them as strings, dropping nulls; anything but an object is no attributes.
 */
object VariantAttributesSerializer : JsonTransformingSerializer<Map<String, String>>(
    MapSerializer(String.serializer(), String.serializer()),
) {
    override fun transformDeserialize(element: JsonElement): JsonElement {
        val o = element as? JsonObject ?: return JsonObject(emptyMap())
        return JsonObject(o.mapNotNull { (k, v) ->
            val p = v as? JsonPrimitive ?: return@mapNotNull null
            if (p is JsonNull) null else k to JsonPrimitive(p.content)
        }.toMap())
    }
}

@Serializable
data class Order(
    val id: String,
    @SerialName("wa_id") val waId: String = "",
    @SerialName("session_id") val sessionId: String? = null,
    @SerialName("event_type") val eventType: String? = null,
    @Serializable(with = OrderItemsSerializer::class) val items: List<OrderItem> = emptyList(),
    val subtotal: Double = 0.0,
    val currency: String = "KES",
    /** Raw: "open" | "pending" | "confirmed" | "delivered" | "cancelled" */
    @SerialName("status") val rawStatus: String = "open",
    @SerialName("payment_status") val paymentStatus: String? = null,
    @SerialName("fulfillment_status") val fulfillmentStatus: String? = null,
    @SerialName("reply_text") val replyText: String? = null,
    val channel: String = "whatsapp",
    val state: JsonObject? = null,
    @SerialName("created_at") val createdAt: String = "",
    @SerialName("updated_at") val updatedAt: String? = null,
    @SerialName("contact_name") val contactName: String? = null,
    @SerialName("contact_phone") val contactPhone: String? = null,
    @SerialName("hub_order_id") val hubOrderId: Long? = null,
    @SerialName("hub_order_number") val hubOrderNumber: String? = null,
    @SerialName("hub_push_status") val hubPushStatus: String? = null,
    @SerialName("hub_last_error") val hubLastError: String? = null,
    @SerialName("hub_public_token") val hubPublicToken: String? = null,
    @SerialName("hub_public_url") val hubPublicUrl: String? = null,
    /** What the HUB says — distinct from [status], our own triage flag. */
    @SerialName("hub_status") val hubStatus: String? = null,
    @SerialName("hub_payment_status") val hubPaymentStatus: String? = null,
) {
    /** mapOrder(): "open" is a cart snapshot that was never an order → shown as pending. */
    val status: String get() = if (rawStatus == "open") "pending" else rawStatus
    val customerName: String get() = contactName ?: waId
    val total: Double get() = subtotal
}

// ── Stats, calls, attribution ───────────────────────────────────────────────

@Serializable
data class ChannelCount(val channel: String = "", val count: Int = 0, val open: Int = 0)

@Serializable
data class Stats(
    @SerialName("open_conversations") val openConversations: Int = 0,
    @SerialName("human_conversations") val humanConversations: Int = 0,
    @SerialName("ai_conversations") val aiConversations: Int = 0,
    @SerialName("active_agents") val activeAgents: Int = 0,
    @SerialName("total_agents") val totalAgents: Int = 0,
    @SerialName("total_revenue") val totalRevenue: Double = 0.0,
    @SerialName("total_orders") val totalOrders: Int = 0,
    @SerialName("pending_orders") val pendingOrders: Int = 0,
    @SerialName("delivered_orders") val deliveredOrders: Int = 0,
    @SerialName("confirmed_orders") val confirmedOrders: Int = 0,
    @SerialName("cancelled_orders") val cancelledOrders: Int = 0,
    @SerialName("in_stock_items") val inStockItems: Int = 0,
    @SerialName("total_items") val totalItems: Int = 0,
    @SerialName("channel_breakdown") val channelBreakdown: List<ChannelCount> = emptyList(),
)

/**
 * One call row as services/call_log.py `serialize` builds it (GET /admin/calls,
 * GET /admin/calls/{id}, the `call` of a `call_update` frame and of a thread's
 * call event). Every field has a default: a legacy row, a bare row the
 * recording upload created, or a key the server adds later never fails the
 * decode ([ke.co.bethanyhouse.neema.core.net.NeemaJson] ignores unknown keys).
 */
@Serializable
data class Call(
    val id: String = "",
    @SerialName("call_id") val callId: String = "",
    @SerialName("wa_id") val waId: String? = null,
    val name: String? = null,
    @SerialName("person_id") val personId: String? = null,
    /** The customer's WhatsApp conversation, for "Open chat" (null before they ever wrote). */
    @SerialName("conversation_id") val conversationId: String? = null,
    /**
     * "whatsapp" | "messenger" (CALLING_UX.md §2.0). A Messenger row has no
     * [waId]: its customer is [externalId], their PSID — never shown.
     */
    val channel: String = "whatsapp",
    /** The customer's handle on [channel]: the wa_id on WhatsApp, the PSID on Messenger. */
    @SerialName("external_id") val externalId: String? = null,
    val direction: String = "inbound",
    /**
     * ringing | answered | completed | missed | declined | callback | no_answer |
     * rejected (the customer declined OUR call) | cancelled | failed (legacy
     * rows may still say `ended` = completed).
     */
    val status: String = "",
    val duration: Int? = null,
    @SerialName("agent_id") val agentId: String? = null,
    @SerialName("agent_name") val agentName: String? = null,
    @SerialName("started_at") val startedAt: String? = null,
    @SerialName("answered_at") val answeredAt: String? = null,
    @SerialName("ended_at") val endedAt: String? = null,
    val summary: String? = null,
    /**
     * The AI's read of the call (call_transcribe.py), kept raw and read field by
     * field through [insights]: one odd value never sinks the whole call log.
     */
    @SerialName("insights") val insightsRaw: JsonElement? = null,
    /** none | recorded | pending | processing | done | failed */
    @SerialName("transcript_status") val transcriptStatus: String? = null,
    @SerialName("has_recording") val hasRecording: Boolean = false,
    /** WhatsApp voicemail for this call arrived (the audio is in the chat as a normal message). */
    @SerialName("has_voicemail") val hasVoicemail: Boolean = false,
    /** A missed / callback call nobody has returned or marked done yet. */
    @SerialName("follow_up_open") val followUpOpen: Boolean = false,
    @SerialName("follow_up_done_at") val followUpDoneAt: String? = null,
    /** The call ended without its audio ever connecting (server `audio_failed`): "Audio failed", never talk time. */
    @SerialName("audio_failed") val audioFailed: Boolean = false,
) {
    /** [insightsRaw] read leniently (null when absent or not an object). Not serialized. */
    val insights: CallInsights? by lazy(LazyThreadSafetyMode.PUBLICATION) { CallInsights.of(insightsRaw) }
}

/**
 * `insights` on a call row: what the customer wanted, what was agreed, and
 * the follow-up the AI drafted. Every field is optional; lists that arrive as
 * a single string (or hold numbers / objects) still read as text.
 */
data class CallInsights(
    val intent: String? = null,
    val products: List<String> = emptyList(),
    val objections: List<String> = emptyList(),
    val commitments: List<String> = emptyList(),
    val nextAction: String? = null,
    /** A reply the agent may put in the composer ("Use as reply") — never sent by itself. */
    val followUpMessage: String? = null,
    val sentiment: String? = null,
) {
    val isEmpty: Boolean get() = intent == null && products.isEmpty() && objections.isEmpty() && commitments.isEmpty() &&
        nextAction == null && followUpMessage == null && sentiment == null

    companion object {
        private fun text(e: JsonElement?): String? = when (e) {
            is JsonPrimitive -> e.contentOrNull?.trim()?.takeIf { it.isNotEmpty() && it != "null" }
            is JsonObject -> (e["name"] ?: e["text"] ?: e["title"])?.let(::text)
            else -> null
        }
        private fun texts(e: JsonElement?): List<String> = when (e) {
            is JsonArray -> e.mapNotNull(::text)
            null, is JsonNull -> emptyList()
            else -> listOfNotNull(text(e))
        }

        fun of(raw: JsonElement?): CallInsights? {
            val o = raw as? JsonObject ?: return null
            val i = CallInsights(
                intent = text(o["intent"]), products = texts(o["products"]), objections = texts(o["objections"]),
                commitments = texts(o["commitments"]), nextAction = text(o["next_action"]),
                followUpMessage = text(o["follow_up_message"]), sentiment = text(o["sentiment"]),
            )
            return i.takeUnless { it.isEmpty }
        }
    }
}

/**
 * GET /admin/calls/permission: may we call this customer? Meta's answer is the
 * truth ([source] "meta"); our store stands in when Meta can't be reached
 * ("store"). Every field past [permanent] is newer (CALLING_UX.md §2.1): an
 * older server leaves them null / false / 0 and the clients behave as before.
 */
@Serializable
data class CallPermission(
    @SerialName("wa_id") val waId: String? = null,
    /** granted | denied | requested | unknown (never asked — a call may still go through). */
    val status: String = "unknown",
    @SerialName("expires_at") val expiresAt: String? = null,
    val permanent: Boolean = false,
    /** no_permission | temporary | permanent, or null when Meta was unreachable. */
    @SerialName("meta_status") val metaStatus: String? = null,
    /** Meta says a call can be placed now (null: the server didn't say). */
    @SerialName("can_call") val canCall: Boolean? = null,
    /** A call request can be sent now (null: the server didn't say). */
    @SerialName("can_request") val canRequest: Boolean? = null,
    /** When the request limit (1 a day, 2 a week) lets us ask again. */
    @SerialName("request_available_at") val requestAvailableAt: String? = null,
    @SerialName("calls_left_today") val callsLeftToday: Int? = null,
    /** WhatsApp removed the permission after unanswered calls. */
    val revoked: Boolean = false,
    /** Our last outbound calls to them that went unanswered / were declined (WhatsApp revokes at 4). */
    @SerialName("unanswered_streak") val unansweredStreak: Int = 0,
    /** meta | store */
    val source: String? = null,
    /** When we asked (the store's own record, when the server passes it on). */
    @SerialName("requested_at") val requestedAt: String? = null,
    /** When this record was written (the request-permission reply and the live event carry it). */
    val at: String? = null,
    /** "messenger" on a Messenger answer (whose customer is [externalId], the PSID); absent = WhatsApp. */
    val channel: String? = null,
    @SerialName("external_id") val externalId: String? = null,
)

/**
 * POST /admin/calls/request-permission → {ok, permission, route, already_permitted?}.
 * [route]: free_form (inside the 24 h window) | template (outside it).
 */
@Serializable
data class PermissionRequestResponse(
    val ok: Boolean = true,
    val permission: CallPermission? = null,
    val route: String? = null,
    /** They already allowed calls permanently: nothing to ask — call now. */
    @SerialName("already_permitted") val alreadyPermitted: Boolean = false,
)

@Serializable
data class CallTranscript(
    @SerialName("call_id") val callId: String = "",
    val status: String = "",
    val transcript: String? = null,
    val summary: String? = null,
    val language: String? = null,
    @SerialName("has_recording") val hasRecording: Boolean = false,
    @SerialName("recording_url") val recordingUrl: String? = null,
    /** The AI's read of the call, as on the row (see [Call.insights]). */
    @SerialName("insights") val insightsRaw: JsonElement? = null,
    /** none | recorded | queued | processing | done | failed — [status] folded to its kind (newer servers). */
    val state: String? = null,
    /** When [state] is "failed": why, in words. */
    val failure: String? = null,
) {
    val insights: CallInsights? by lazy(LazyThreadSafetyMode.PUBLICATION) { CallInsights.of(insightsRaw) }
}

@Serializable
data class IceServer(
    val urls: JsonElement? = null,
    val username: String? = null,
    val credential: String? = null,
)

@Serializable
data class IceConfig(
    @SerialName("ice_servers") val iceServers: List<IceServer> = emptyList(),
    val record: Boolean? = null,
    /** Recordings get transcribed (Whisper on): the UI may promise a summary. */
    val transcribe: Boolean? = null,
    /** …and without anyone asking (whisper_auto): "summary in a minute". */
    @SerialName("auto_transcribe") val autoTranscribe: Boolean? = null,
    /**
     * WhatsApp records and transcribes the call itself (the customer hears a
     * short announcement): after a call "Summary in a minute", even when this
     * device recorded nothing.
     */
    @SerialName("meta_transcription") val metaTranscription: Boolean? = null,
    /** Which channels can call right now (the same as GET /calls/channels). */
    val channels: CallChannels? = null,
    /** Our own relay (coturn) is among [iceServers], not only the public fallback. */
    val relay: Boolean? = null,
)

/** One channel's calling, as GET /calls/channels says it. */
@Serializable
data class ChannelCalling(
    val inbound: Boolean = false,
    val outbound: Boolean = false,
    val video: Boolean = false,
    /** What the softphone builds for a customer's call: "answer" (WhatsApp) or "offer" (Messenger). */
    val sdp: String? = null,
)

/**
 * GET /calls/channels (and ice-config `channels`): which channels can take and
 * place a call right now. Messenger sits behind the server's
 * `messenger_calling_enabled` switch; Instagram never calls.
 */
@Serializable
data class CallChannels(
    val whatsapp: ChannelCalling = ChannelCalling(inbound = true, outbound = true, sdp = "answer"),
    val messenger: ChannelCalling = ChannelCalling(),
    val instagram: ChannelCalling = ChannelCalling(),
)

/**
 * The SDP Meta sends back for a Messenger call (POST /calls/{id}/answer with
 * our offer, POST /calls/connect with channel messenger): [sdp] is Meta's
 * answer; [renegotiation], when present, an offer to apply after it — a
 * plain string or `{sdp_type, sdp}` (the docs show both). A WhatsApp answer
 * carries neither.
 */
@Serializable
data class CallSdpResponse(
    val ok: Boolean = true,
    @SerialName("call_id") val callId: String = "",
    val channel: String? = null,
    val sdp: String? = null,
    @SerialName("sdp_type") val sdpType: String? = null,
    val renegotiation: JsonElement? = null,
) {
    /** The renegotiation offer's SDP, whichever shape it came in (null when none). */
    val renegotiationSdp: String? get() = when (val r = renegotiation) {
        is JsonPrimitive -> r.contentOrNull?.takeIf { r.isString && it.isNotBlank() }
        is JsonObject -> (r["sdp"] as? JsonPrimitive)?.contentOrNull?.takeIf { it.isNotBlank() }
        else -> null
    }
}

/** One holiday in the call hours: WhatsApp's "YYYY-MM-DD" and "HHMM" times. */
@Serializable
data class CallHoliday(
    val date: String? = null,
    @SerialName("start_time") val startTime: String? = null,
    @SerialName("end_time") val endTime: String? = null,
)

/** One opening slot of the weekly call hours ("MONDAY", "0900", "1700"). */
@Serializable
data class CallHoursSlot(
    @SerialName("day_of_week") val dayOfWeek: String? = null,
    @SerialName("open_time") val openTime: String? = null,
    @SerialName("close_time") val closeTime: String? = null,
)

@Serializable
data class CallHours(
    /** ENABLED | DISABLED */
    val status: String? = null,
    @SerialName("timezone_id") val timezoneId: String? = null,
    @SerialName("weekly_operating_hours") val weekly: List<CallHoursSlot> = emptyList(),
    @SerialName("holiday_schedule") val holidays: List<CallHoliday> = emptyList(),
)

@Serializable
data class CallVoicemail(
    /** ENABLED | DISABLED */
    val status: String? = null,
    /** REJECT and / or TIMEOUT */
    val triggers: List<String>? = null,
    @SerialName("timeout_seconds") val timeoutSeconds: Int? = null,
)

/** GET /admin/calls/settings: the number's WhatsApp calling settings (manage_settings). */
@Serializable
data class CallingSettings(
    /** ENABLED | DISABLED */
    val status: String? = null,
    /** DEFAULT | DISABLE_ALL | HIDE_IN_CHAT */
    @SerialName("call_icon_visibility") val callIconVisibility: String? = null,
    /** ENABLED | DISABLED: a customer who calls us lets us call them back for 7 days. */
    @SerialName("callback_permission_status") val callbackPermissionStatus: String? = null,
    @SerialName("call_hours") val callHours: CallHours? = null,
    val voicemail: CallVoicemail? = null,
    /** Meta's restrictions on calling (read-only), kept raw: their shape isn't documented. */
    val restrictions: List<JsonElement> = emptyList(),
    @SerialName("last_restriction_event") val lastRestrictionEvent: JsonElement? = null,
)

/** POST /admin/calls/settings → {ok, sent, settings}. */
@Serializable
data class CallingSettingsSaved(val ok: Boolean = true, val settings: CallingSettings? = null)

/** GET /admin/calls/permission-template: the call-request template used outside the 24 h window. */
@Serializable
data class PermissionTemplate(
    val configured: Boolean = false,
    val name: String? = null,
    val language: String? = null,
    /** env | app */
    val source: String? = null,
    @SerialName("waba_configured") val wabaConfigured: Boolean = false,
    /** Null when Meta couldn't be asked. */
    val exists: Boolean? = null,
    /** approved | pending | rejected | … | null */
    val status: String? = null,
    val category: String? = null,
)

@Serializable
data class CallOffer(
    @SerialName("call_id") val callId: String = "",
    /** The caller's offer (WhatsApp). Null on a Messenger call: Meta sends none. */
    val sdp: String? = null,
    val from: String? = null,
    val channel: String? = null,
    /** Messenger (§2.0): WE build the offer and send it through /answer; Meta's reply carries the answer. */
    @SerialName("offer_required") val offerRequired: Boolean = false,
)

@Serializable
data class AttributionRow(
    val source: String = "",
    val post: String? = null,
    @SerialName("post_title") val postTitle: String? = null,
    val leads: Int = 0,
    val orders: Int = 0,
    val revenue: Double = 0.0,
    @SerialName("paid_revenue") val paidRevenue: Double = 0.0,
)

@Serializable
data class Unattributed(val orders: Int = 0, val revenue: Double = 0.0, @SerialName("paid_revenue") val paidRevenue: Double = 0.0)

@Serializable
data class AttributionTotals(val leads: Int = 0, val orders: Int = 0, val revenue: Double = 0.0)

@Serializable
data class Attribution(
    val sources: List<AttributionRow> = emptyList(),
    val unattributed: Unattributed = Unattributed(),
    val totals: AttributionTotals = AttributionTotals(),
)

// ── Small response envelopes ────────────────────────────────────────────────

@Serializable data class OkResponse(val ok: Boolean = true)
/** POST /admin/calls/{id}/diagnostics: the server's one-sentence reading of a failed call's audio. */
@Serializable data class DiagnosticsResponse(val ok: Boolean = true, val reading: String? = null)
@Serializable data class AnswerResponse(val answer: String = "")
@Serializable data class SentResponse(val ok: Boolean = true, val sent: String = "")
@Serializable data class DraftResponse(val draft: String? = null)
@Serializable data class TranslateResponse(val text: String = "", val lang: String? = null)
@Serializable data class ResolveResponse(@SerialName("conversation_id") val conversationId: String? = null)
@Serializable data class RecoverMediaResponse(
    val ok: Boolean = true,
    @SerialName("media_url") val mediaUrl: String = "",
    @SerialName("media_type") val mediaType: String? = null,
)
@Serializable data class VideoUrlResponse(@SerialName("video_url") val videoUrl: String = "")
@Serializable data class DealsResponse(val deals: List<Deal> = emptyList())
@Serializable data class ActionsResponse(val actions: List<PlannedAction> = emptyList())
@Serializable
data class WorkspaceHold(
    val reason: String,
    val until: String,
    @SerialName("check_in_at") val checkInAt: String? = null,
)

@Serializable
data class WorkspaceQuote(
    @SerialName("message_id") val messageId: String,
    val at: String,
    val lines: List<Line>,
) {
    @Serializable data class Line(val name: String, val currency: String, val price: String)
}

@Serializable data class ActivityResponse(
    val events: List<ActivityEvent> = emptyList(),
    /** Whether the viewer may see orders in this ledger (#441). Absent on older API builds. */
    @SerialName("orders_visible") val ordersVisible: Boolean? = null,
    val hold: WorkspaceHold? = null,
    val quote: WorkspaceQuote? = null,
)
@Serializable data class DirectivesResponse(val directives: String = "", @SerialName("max_chars") val maxChars: Int = 0)
@Serializable data class StagesResponse(val stages: List<String> = emptyList())
@Serializable data class OfferPutResponse(val ok: Boolean = true, val campaign: Campaign? = null, val running: Boolean = false, val says: String = "")
@Serializable data class InviteResponse(val ok: Boolean = true, @SerialName("wa_id") val waId: String = "")
@Serializable data class ConnectResponse(val ok: Boolean = true, @SerialName("call_id") val callId: String = "")
@Serializable data class TranscribeResponse(val ok: Boolean = true, val status: String = "")
@Serializable data class RecordingResponse(val ok: Boolean = true, @SerialName("will_transcribe") val willTranscribe: Boolean? = null)
@Serializable data class RoleAssignResponse(val ok: Boolean = true, val permissions: List<String> = emptyList())
