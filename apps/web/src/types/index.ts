import type { MessageMeta } from "@/lib/messageKinds";
import type { ApiCall } from "@/lib/api";

// ── Channel types ─────────────────────────────────────────────────────────────
export type Channel =
    | "whatsapp"
    | "messenger"
    | "facebook"
    | "instagram"
    | "tiktok"
    | "email"
    | "sms";

// ── Domain models ─────────────────────────────────────────────────────────────
export type InterceptMode = "ai" | "human" | "paused";
export type ConversationStatus = "open" | "closed";
export type OrderStatus = "pending" | "confirmed" | "delivered" | "cancelled";
export type PaymentMethod = "mpesa" | "cod";
export type AgentRole = "admin" | "agent" | "readonly" | "supervisor";
export type ToastType = "success" | "error" | "warning" | "info";
export type ThemeMode = "light" | "dark";

export interface Conversation {
    id: string;
    wa_id: string;
    // Channel-native handle (wa_id | Messenger PSID | IG IGSID). == wa_id for
    // WhatsApp; the only customer key for channels whose wa_id is null.
    external_id?: string | null;
    // The resolved human — conversations sharing it are one customer across channels.
    person_id?: string | null;
    name: string | null;
    avatar_url?: string | null;
    channel: Channel;
    intercept_mode: InterceptMode;
    /** Lead-pipeline stage for the row chip (new/contacted/qualified/…). */
    lead_stage?: string | null;
    follow_up_due?: boolean;
    customer_state?: string | null;
    language?: string | null;
    status: ConversationStatus;
    last_message_preview: string;
    last_message: string;
    last_message_at: string;
    staff_reply_until?: string | null;
    assigned_agent_id: string | null;
    assigned_agent_name?: string | null;
    /** An open "please hand this chat over" ask (services/handover.py). */
    handover_request?: HandoverRequest | null;
    unread: number;
    staff_unanswered?: number;
    unread_count: number;
    contact_name: string | null;
    contact_phone: string;
    reported_phone?: string | null;
    profile_updated_at?: string | null;
    country?: string | null;
    country_iso?: string | null;
    /** Completed (hub-paid) orders for the customer behind this row. */
    orders_count?: number;
    flag_url?: string | null;
    tags?: string[];
    created_at?: string;
}

// ── System event kinds ────────────────────────────────────────────────────────
// Each kind maps to one InterceptAction row or a flag written by the backend.
export type SystemEventKind =
    | "escalated"       // AI could not satisfy — conversation flagged for human
    | "intercept"       // Agent claimed the conversation
    | "release"         // Agent released back to AI
    | "transfer"        // Conversation transferred to another agent
    | "approve_draft"   // Agent approved an AI-generated draft
    | "pause"           // Replies held until someone resumes
    | "flag"            // Generic "Needs Attention" flag
    | "call";           // A WhatsApp call with this customer (Message.call has the row)

// ── Thread item — either a chat message or an inline system event ─────────────
export interface PrivateCommentReply {
    comment_id: string;
    text: string;
    status: "accepted" | "failed" | "unknown";
    translation: string | null;
    messenger_conversation_id: string | null;
    thread_url: string | null;
    page_inbox_url: string | null;
}

export interface Message {
    id: string;
    // "message" is the default (regular chat bubble).
    // "system_event" renders as an inline divider pill + optional banner.
    type?: "message" | "system_event";
    direction: "inbound" | "outbound";
    sender: "user" | "ai" | "human_agent";
    text: string;
    created_at: string;
    isNote?: boolean;
    // Team-facing reading glass: English rendering of a foreign-language
    // message (either direction), shown gray under the bubble. Dashboard-only.
    translation?: string | null;
    translated_from?: string | null;
    // A voice note's transcription (API services/voice_notes): none | queued |
    // processing | done | silent | failed:<reason>; the spoken language (ISO);
    // and, when it failed or heard nothing, why — in words for the team.
    transcript_status?: string | null;
    transcript_lang?: string | null;
    transcript_note?: string | null;
    agent_name?: string;
    // Populated when type === "system_event"
    event_kind?: SystemEventKind;
    // Human-readable reason text (e.g. escalation reason from the AI)
    event_reason?: string | null;
    // event_kind "call": the call row (status, duration, summary, insights)
    call?: ApiCall | null;
    // Media
    media_type?: "image" | "document" | "video" | "audio" | null;
    media_id?: string | null;
    media_url?: string | null;
    media_caption?: string | null;
    mime_type?: string | null;
    filename?: string | null;
    private_reply?: PrivateCommentReply | null;
    // For Facebook/Instagram comment messages: the source post this comment
    // replies to, so the agent sees WHAT is being commented on. For our OUTBOUND
    // public reply, `reply_to` = the comment id it answers (so the inbox threads
    // reply-under-comment, the way Facebook does).
    comment_context?: {
        post_id?: string;
        title?: string;
        permalink?: string;
        thumb?: string;
        reply_to?: string;
    } | null;
    // What a non-plain inbound message IS (server: services/inbound_kinds.py):
    // a location, contact, reaction, call-permission reply, cart, or a type
    // WhatsApp won't show businesses — with Meta's type + error. Rendered by
    // lib/messageKinds.ts. Null for plain text / media.
    meta?: MessageMeta | null;
    staff_payment_report?: boolean;
    // When this message is a reply to an earlier one in the same conversation:
    // the quoted message's id + a snippet + who sent it, so the bubble shows it.
    reply_to?: {
        id: string;
        text: string | null;
        sender: string | null;
        // Quoted media (resolved server-side from the quoted message) so a
        // reply-to-an-image renders the actual thumbnail, WhatsApp-style.
        media_type?: string | null;
        media_url?: string | null;
    } | null;
}

export type MessagesMap = Record<string, Message[]>;

export interface OrderItem {
    name: string;
    qty: number;
    quantity: number;
    unit: number;
    unit_price: number;
    total: number;
    catalog_item_id?: string;
    sku?: string;
}

export interface Order {
    id: string;
    wa_id: string;
    customer_name: string;
    contact_name: string;
    contact_phone: string;
    items: OrderItem[];
    subtotal: number;
    total: number;
    status: OrderStatus;
    payment: PaymentMethod;
    currency: string;
    notes?: string;
    created_at: string;
    channel?: string;

    // Hub linkage. `status` above is OUR triage flag; hub_status is what the
    // hub says — the two are kept apart on purpose.
    hub_order_id?: number | null;
    hub_order_number?: string | null;
    hub_push_status?: string | null;
    hub_last_error?: string | null;
    hub_public_token?: string | null;
    hub_status?: string | null;
    hub_payment_status?: string | null;
}

export interface Agent {
    id: string;
    name: string;
    email: string;
    role: AgentRole;
    permissions?: string[];
    is_available: boolean;
    is_superuser: boolean;
    active_convs: number;
    avatar_url: string | null;
    last_seen_at: string | null;
    created_at: string;
    joined_at: string;
    department?: string;
    custom_role_id?: string | null;
    custom_permissions?: string[] | null;
    role_name?: string | null;
    role_color?: string | null;
    role_permissions?: string[] | null;
}

export interface CatalogVariant {
    variant_id?: number | null;
    sku?: string;
    name?: string;
    /** ONE name everywhere: "<product> — <what tells it apart>", e.g. "Straight Collar — 8 inch". */
    label?: string;
    attributes?: Record<string, string>;
    price_kes?: number | null;
    price_usd?: number | null;
}
export interface CatalogItem {
    id: string;
    sku: string;
    name: string;
    aliases?: string[];
    category: string;
    category_icon?: string | null;
    category_color?: string | null;
    price: number;
    unit?: string;
    in_stock: boolean;
    description: string;
    // Present when sourced from the Bethany House hub (the live source of truth).
    hub_product_id?: number | null;
    available_qty?: number | null;
    // Hub product imagery + per-variant pricing (so the operator sees exactly the
    // photo, price range and options the customer sees).
    image_url?: string | null;
    thumbnail_url?: string | null;
    price_kes?: number | null;
    price_usd?: number | null;
    product_type?: string | null;
    variants?: CatalogVariant[];
    price_min_kes?: number | null;
    price_max_kes?: number | null;
}

export interface ActivityEntry {
    id: number;
    user: string;
    action: string;
    target: string;
    at: string;
}

export interface RoleDefinition {
    label: string;
    color: string;
    description: string;
    permissions: string[];
}

export type RoleDefinitions = Record<AgentRole, RoleDefinition>;

export interface PermissionDef {
    key: string;
    label: string;
    group: string;
}

// ── UI / App models ──────────────────────────────────────────────────────────
export interface ToastState {
    msg: string;
    type: ToastType;
}

export interface Session {
    user: {
        email: string;
        name: string;
        role: AgentRole;
    };
}

export interface NavItem {
    id: string;
    icon: React.ReactNode;
    label: string;
    badge?: number | null;
}

export type ViewId =
    | "conversations"
    | "calls"
    | "orders"
    | "deals"
    | "leads"
    | "reports"
    | "performance"
    | "agents"
    | "catalog"
    | "overview"
    | "profile"
    | "settings";

/** "Open this customer's chat" — from the call card, the minimised call, the
 *  Calls view, Deals, a hub deep link. `key` is a wa_id / external_id (or the
 *  hub's "digits|REF"); `conversationId` wins when the caller already knows
 *  the thread; `prefill` lands in the composer (never sent). */
export interface OpenChatRequest {
    key: string;
    conversationId?: string | null;
    name?: string | null;
    prefill?: string | null;
}

export interface SharedViewProps {
    onToast: (msg: string, type?: ToastType) => void;
    isMobile: boolean;
}
/** Someone asked the colleague holding a chat to hand it over (owner, 2026-11-04). */
export interface HandoverRequest {
    id: string;
    from_agent_id: string;
    from_agent_name: string;
    holder_agent_id: string | null;
    at: string | null;
}
