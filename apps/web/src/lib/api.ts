import axios from "axios";
import type {
    Conversation,
    Channel,
    Message,
    SystemEventKind,
    Agent,
    Order,
    OrderStatus,
    CatalogItem,
    MessagesMap,
    PaymentMethod,
} from "@/types";

export const api = axios.create({
    baseURL: process.env.NEXT_PUBLIC_API_URL,
    withCredentials: true,
});

// ── Base ──────────────────────────────────────────────────────────────────────

const BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000/api";

/**
 * Build auth headers.
 *
 * Token resolution order:
 *  1. window.__neema_token  (set synchronously in page.tsx render body)
 *  2. getSession() fallback (for edge cases where window cache is cold)
 */
async function authHeaders(): Promise<HeadersInit> {
    let token: string | undefined;

    if (typeof window !== "undefined") {
        token = (window as any).__neema_token;
    }

    if (!token) {
        try {
            const { getSession } = await import("next-auth/react");
            const session = await getSession();
            token = (session as any)?.accessToken;
            if (token && typeof window !== "undefined") {
                (window as any).__neema_token = token;
            }
        } catch {
            // Not in browser context — proceed unauthenticated
        }
    }

    return {
        "Content-Type": "application/json",
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
    };
}

/** Token only — no Content-Type header, for multipart FormData requests. */
async function authToken(): Promise<string | undefined> {
    if (typeof window !== "undefined" && (window as any).__neema_token) {
        return (window as any).__neema_token;
    }
    try {
        const { getSession } = await import("next-auth/react");
        const session = await getSession();
        return (session as any)?.accessToken;
    } catch {
        return undefined;
    }
}

async function req<T>(
    method: string,
    path: string,
    body?: unknown,
    signal?: AbortSignal,
): Promise<T> {
    const headers = await authHeaders();
    // A request that never settles is a spinner that never dies: a dropped
    // connection (net::ERR_CONNECTION_RESET mid-transfer) left the thread pane
    // "loading forever" (owner, 2026-08-19). 30s is generous for every admin
    // call; media uploads have their own longer-lived paths below.
    let res: Response;
    try {
        res = await fetch(`${BASE}${path}`, {
            method,
            headers,
            credentials: "include",
            // A caller's own signal (a read superseded by a newer one) joins
            // the 30s limit: whichever fires first ends the request.
            signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(30_000)])
                : AbortSignal.timeout(30_000),
            ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
        });
    } catch (e: any) {
        // Cancelled by its caller: not a failure, and never reported as one.
        if (signal?.aborted) throw Object.assign(new Error(`${method} ${path} → cancelled`), { name: "AbortError" });
        if (e?.name === "TimeoutError" || e?.name === "AbortError") {
            throw new Error(`${method} ${path} → timed out after 30s`);
        }
        throw e;
    }

    // ── 401 → fire session-expired event instead of throwing generically ──────
    if (res.status === 401) {
        if (typeof window !== "undefined") {
            delete (window as any).__neema_token;
            delete (window as any).__neema_refresh_token;
            window.dispatchEvent(new CustomEvent("neema:session-expired"));
        }
        throw new Error(`${method} ${path} → 401: Session expired`);
    }

    if (!res.ok) {
        const err = await res.text();
        // Same message as always (older callers parse it); newer ones read the
        // structured refusal ({detail, code, action, …} + X-Neema-Reason) off
        // the error itself via apiErrorInfo().
        let parsed: unknown = null;
        try { parsed = JSON.parse(err); } catch { parsed = null; }
        throw Object.assign(new Error(`${method} ${path} → ${res.status}: ${err}`), {
            status: res.status,
            reason: res.headers.get("X-Neema-Reason"),
            body: parsed && typeof parsed === "object" ? parsed : null,
        });
    }
    if (res.status === 204) return undefined as T;
    return res.json();
}

export interface PendingQuotation {
    id: string;
    conversation_id: string;
    channel: string;
    request: string;
    reason: string;
    hub_quotation_id?: number | null;
    requested_at: string;
    name: string;
}

/** A reel staff registered (services/product_records on the API). */
export interface ReelProduct {
    id: string;
    product_name: string;
    variant_sku: string | null;
    variant_label: string | null;
    includes: string | null;
    start_s: number | null;
    end_s: number | null;
    status?: string;
}
export interface ReelRecord {
    code: string;
    status: string;
    origin: string;
    title: string | null;
    approved_description: string | null;
    verified: boolean;
    verified_by: string | null;
    products: ReelProduct[];
    publications: { id: string; platform: string; post_id: string | null; url: string | null; status?: string }[];
    history: { revision: number; action: string; actor: string | null; at: string }[];
}
export interface HubVariantChoice {
    hub_product_id: number | string;
    name: string;
    description: string;
    variants: { sku: string; label: string; in_stock: boolean }[];
}

export const recordsApi = {
    /** Is this post one of our registered reels? */
    forPost: (postId: string, channel?: string) =>
        get<{ post_id: string; record: ReelRecord | null }>(
            `/admin/posts/${encodeURIComponent(postId)}/record` +
            (channel ? `?channel=${encodeURIComponent(channel)}` : ""),
        ),
    variants: (q: string) =>
        get<{ products: HubVariantChoice[] }>(`/admin/records/variants?q=${encodeURIComponent(q)}`),
    /** Register the reel file itself; its hash becomes its permanent VID. */
    register: async (file: File, title?: string): Promise<ReelRecord> => {
        const token = await authToken();
        const form = new FormData();
        form.append("file", file);
        if (title) form.append("title", title);
        const res = await fetch(`${BASE}/admin/records/videos`, {
            method: "POST",
            headers: token ? { Authorization: `Bearer ${token}` } : {},
            credentials: "include",
            body: form,
        });
        if (!res.ok) throw new Error(`register → ${res.status}: ${await res.text()}`);
        return res.json();
    },
    link: (code: string, products: { product: string; variant_sku?: string; includes?: string; start_s?: number; end_s?: number }[]) =>
        put<ReelRecord>(`/admin/records/videos/${code}/products`, { products }),
    approve: (code: string, description: string) =>
        post<ReelRecord>(`/admin/records/videos/${code}/approve`, { description }),
    publish: (code: string, body: { platform: string; post_id?: string; url?: string; caption?: string }) =>
        post<ReelRecord>(`/admin/records/videos/${code}/publications`, body),
    retire: (code: string, why: string) => post<ReelRecord>(`/admin/records/videos/${code}/retire`, { why }),
};

/** One note per thread, edited in place by the team. */
export interface TeamNote {
    text: string;
    by_name: string | null;
    at: string | null;
}

export interface StaffMemory {
    text: string;
    hold_payment_reminders: boolean;
    version: string | null;
    at: string | null;
    by_name: string | null;
}

export interface PostIdentity {
    post_id: string;
    channel: string;
    product: string | null;
    slug?: string;
    source?: string;
    confidence?: number;
    trusted?: boolean;
    evidence?: string;
}

const get = <T>(path: string, signal?: AbortSignal) => req<T>("GET", path, undefined, signal);
const post = <T>(path: string, body: unknown) => req<T>("POST", path, body);

// ── Account recovery (no session needed) ──────────────────────────────────────
// The reset link is mailed to the business recovery inbox (owner, 2026-10-12),
// never shown here; the page tells the person where to collect it.
// On the public host `/api/auth/*` is NextAuth's own handler (the sign-in
// flow), so the API's auth router is reached through its other mount,
// `/api/agent-auth/*` — the live probe of /api/auth/forgot-password answered
// "This action with HTTP POST is not supported by NextAuth.js" (2026-10-12).
export const authApi = {
    forgotPassword: (email: string) =>
        post<{ ok: boolean; message: string; inbox: string }>("/agent-auth/forgot-password", { email }),
    resetPassword: (token: string, password: string) =>
        post<{ ok: boolean; email: string }>("/agent-auth/reset-password", { token, password }),
};
const patch = <T>(path: string, body: unknown) => req<T>("PATCH", path, body);
const put = <T>(path: string, body: unknown) => req<T>("PUT", path, body);

/** Ask-Neema: the human asks about this customer; answered from everything on file. */
export const askNeema = (convId: string, question: string) =>
    post<{ answer: string }>(`/admin/conversations/${convId}/ask`, { question });

/** Answer-via-Neema: give her the confirmed facts ("yes, we make it — KES 3,500,
 *  ~5 days") and she delivers them to the customer in her own voice, in the
 *  thread's language. Closes the "let me confirm and come right back" promise. */
export const answerViaNeema = (convId: string, facts: string) =>
    post<{ ok: boolean; sent: string }>(`/admin/conversations/${convId}/answer`, { facts });

/** Deals + planned actions — the shared board and Neema's initiative queue. */
export interface ApiDeal {
    id: string;
    conversation_id: string | null;
    customer: string;
    wa_id: string | null;
    channel: string | null;
    title: string | null;
    items: { name?: string; qty?: number; price?: number }[];
    stage: string;
    blocking: string | null;
    next_action: { kind?: string; owner?: string; due_at?: string; note?: string } | null;
    guidance: string | null;
    status: string;
    updated_at: string | null;
}
export interface ApiAction {
    id: string;
    deal_id: string | null;
    conversation_id: string | null;
    due_at: string | null;
    kind: string;
    reason: string | null;
    draft: string | null;
    status: string;
    created_by: string;
    /** Why a needs_approval action waits for a human (null when not stored). */
    approval_reason?: string | null;
}
export const dealsApi = {
    list: (status = "open") => get<{ deals: ApiDeal[] }>(`/admin/deals?status=${status}`),
    patch: (id: string, body: Record<string, unknown>) =>
        patch<{ ok: boolean }>(`/admin/deals/${id}`, body),
};
export const actionsApi = {
    list: (status = "pending") => get<{ actions: ApiAction[] }>(`/admin/actions?status=${status}`),
    approve: (id: string, draft?: string) =>
        post<{ ok: boolean }>(`/admin/actions/${id}/approve`, draft ? { draft } : {}),
    veto: (id: string) => post<{ ok: boolean }>(`/admin/actions/${id}/veto`, {}),
};

/** Standing orders — the owner's live steering Neema reads before every reply. */
export interface ApiRuleProposal { rule: string; status: "pending" | "approved" | "rejected" }
export interface ApiRuleProposals { proposals: ApiRuleProposal[]; learned_rules: string | null }

export const settingsApi = {
    getDirectives: () =>
        get<{ directives: string; max_chars: number }>("/admin/settings/directives"),
    putDirectives: (directives: string) =>
        put<{ ok: boolean; directives: string }>("/admin/settings/directives", { directives }),
    /** Operator-added pipeline stage labels (render between Proposal and Won). */
    getPipelineStages: () =>
        get<{ stages: string[] }>("/admin/settings/pipeline-stages"),
    putPipelineStages: (stages: string[]) =>
        put<{ ok: boolean; stages: string[] }>("/admin/settings/pipeline-stages", { stages }),
    /** The team's reading glass: the switch, plus what it actually cost. */
    getTranslation: () =>
        get<ApiTranslationSetting>("/admin/settings/translation"),
    putTranslation: (enabled: boolean) =>
        put<{ ok: boolean; enabled: boolean }>("/admin/settings/translation", { enabled }),
    /** Unprompted messages: shadow or enforce, and the rules enforced meanwhile. */
    getOutreach: () => get<ApiOutreachSetting>("/admin/settings/outreach"),
    putOutreach: (change: { mode?: "shadow" | "enforce"; enforced_rules?: string[] }) =>
        put<{ ok: boolean; mode: "shadow" | "enforce"; enforced_rules: string[] }>(
            "/admin/settings/outreach", change),
    /** The offer Neema states outright while it runs. */
    /** The weekly distillation's rule proposals (GET /admin/settings/proposals) and
     *  the owner's verdict on one (POST …/{idx}/{approve|reject}; admin only). An
     *  approved rule joins learned_rules and reaches Neema's prompt within minutes. */
    getProposals: () => get<ApiRuleProposals>("/admin/settings/proposals"),
    judgeProposal: (idx: number, verdict: "approve" | "reject") =>
        post<{ ok: boolean }>(`/admin/settings/proposals/${idx}/${verdict}`, {}),
    getOffer: () => get<ApiOfferSetting>("/admin/settings/offer"),
    putOffer: (campaign: ApiCampaign | null) =>
        put<{ ok: boolean; campaign: ApiCampaign | null; running: boolean; says: string }>(
            "/admin/settings/offer", { campaign }),
};

export interface ApiCampaign {
    name: string;
    percent: number;
    scope: "all" | "category" | "products";
    categories: string[];
    skus: string[];
    starts_on: string | null;
    /** Inclusive last day, YYYY-MM-DD. */
    ends_on: string;
}

export interface ApiOfferSetting {
    campaign: ApiCampaign | null;
    /** Declared AND live today — a campaign past its end date is stored but not running. */
    running: boolean;
    /** The sentence Neema is told to say. */
    says: string;
    max_percent: number;
}

export interface ApiOutreachSetting {
    mode: "shadow" | "enforce";
    /** Rules enforced while the mode is still shadow. */
    enforced_rules: string[];
    rules: { id: string; label: string }[];
    default: { mode: "shadow" | "enforce"; rules: string[] };
    /** Counts only (the dispatcher's decisions, Nairobi days). */
    today?: Record<string, number>;
    yesterday?: Record<string, number>;
}

export interface ApiTranslationSetting {
    enabled: boolean;
    /** What TRANSLATE_FOR_TEAM says in the environment — the value before anyone touched the switch. */
    default: boolean;
    /** Real spend from ai_usage (node="translate") over the last 30 days, not an estimate. */
    spend_30d_usd: number;
    calls_30d: number;
}

/** One row of the customer's journey (Activity Log panel). */
export interface ApiActivityEvent {
    id: string;
    kind: string;
    label: string;
    detail?: string | null;
    at: string | null;
    due_at?: string | null;
    source_message_id?: string | null;
    source_conversation_id?: string | null;
    hub_customer_id?: number | null;
    hub_order_id?: number | null;
    hub_order_number?: string | null;
    actor?: "neema";
    /** "customer" (what happened to them) or "technical" (how Neema got there). */
    level?: "customer" | "technical";
    /** Set on a folded row: how many repeated technical steps it stands for. */
    count?: number;
    details?: string[];
    first_at?: string | null;
}

export interface WorkspaceHold {
    reason: string;
    until: string;
    check_in_at?: string | null;
}

export interface WorkspaceQuote {
    message_id: string;
    at: string;
    lines: { name: string; currency: string; price: string }[];
}

export interface ApiActivity {
    hold?: WorkspaceHold | null;
    quote?: WorkspaceQuote | null;
    orders_visible?: boolean;
    events: ApiActivityEvent[];
    /** Counts per level before any filter. Absent on older API builds. */
    levels?: { customer: number; technical: number };
}
const del = <T>(path: string) => req<T>("DELETE", path);

// ── Conversations ─────────────────────────────────────────────────────────────

export interface ApiConversation {
    contact_phone?: string | null;
    reported_phone?: string | null;
    profile_updated_at?: string | null;
    id: string;
    wa_id: string;
    person_id?: string | null;
    external_id?: string | null;
    intercept_mode: "ai" | "human" | "paused";
    follow_up_due?: boolean;
    lead_stage?: string | null;
    /** What they last said about buying (Stage 3): needs_time, comparing, consulting, paid_claim, … */
    customer_state?: string | null;
    /** Their language from their own words (ISO 639-1). */
    language?: string | null;
    assigned_agent_id: string | null;
    assigned_agent_name?: string | null;
    handover_request?: import("@/types").HandoverRequest | null;
    intercept_since: string | null;
    last_message_at: string | null;
    last_message_preview: string | null;
    staff_reply_until?: string | null;
    status: "open" | "closed";
    created_at: string;
    updated_at: string;
    name?: string;
    avatar_url?: string | null;
    /** paid hub orders for this customer — the repeat-buyer badge */
    orders_count?: number;
    channel?: string;
    unread?: number;
    staff_unanswered?: number;
    country?: string | null;
    country_iso?: string;
    flag_url?: string;
    tags?: string[];
}

/**
 * Raw shape returned by GET /admin/conversations/{id}/messages.
 * The backend merges regular messages and system-event rows into one
 * sorted list, distinguished by the `type` field.
 */
export interface ApiThreadItem {
    staff_payment_report?: boolean;
    id: string;
    type: "message" | "system_event";
    direction: "inbound" | "outbound";
    sender: "user" | "ai" | "human_agent";
    text: string;
    created_at: string;
    // Message-specific
    isNote?: boolean;
    agent_name?: string | null;
    media_type?: string | null;
    media_id?: string | null;
    media_url?: string | null;
    media_caption?: string | null;
    mime_type?: string | null;
    filename?: string | null;
    comment_context?: Message["comment_context"];
    private_reply?: Message["private_reply"];
    /** What a non-plain message IS (location, contact, reaction, unsupported …). */
    meta?: Message["meta"];
    /** English under a foreign message (cached server-side), and its language. */
    translation?: string | null;
    translated_from?: string | null;
    /** A voice note's transcription: status, spoken language, why it failed. */
    transcript_status?: string | null;
    transcript_lang?: string | null;
    transcript_note?: string | null;
    reply_to?: { id: string; text: string | null; sender: string | null;
                 media_type?: string | null; media_url?: string | null } | null;
    // System-event-specific
    event_kind?: SystemEventKind | null;
    event_reason?: string | null;
    // event_kind "call": the full call row (outcome, summary, insights)
    call?: ApiCall | null;
}

/** Map a raw thread item from the API to the shared Message type. */
function mapThreadItem(raw: ApiThreadItem): Message {
    return {
        id:            raw.id,
        type:          raw.type ?? "message",
        direction:     raw.direction,
        sender:        raw.sender,
        text:          raw.text ?? "",
        created_at:    raw.created_at,
        isNote:        raw.isNote ?? false,
        agent_name:    raw.agent_name ?? undefined,
        // System event fields — undefined for regular messages
        event_kind:    raw.event_kind ?? undefined,
        event_reason:  raw.event_reason ?? undefined,
        call:          raw.call ?? undefined,
        // Media
        media_type:    (raw.media_type as Message["media_type"]) ?? null,
        media_id:      raw.media_id ?? null,
        media_url:     raw.media_url ?? null,
        media_caption: raw.media_caption ?? null,
        mime_type:     raw.mime_type ?? null,
        filename:      raw.filename ?? null,
        comment_context: raw.comment_context ?? null,
        private_reply: raw.private_reply ?? null,
        meta:          raw.meta ?? null,
        staff_payment_report: raw.staff_payment_report === true,
        // The server sends these on every page; dropping them here meant a
        // reload lost every translation and every voice note's state.
        translation:       raw.translation ?? null,
        translated_from:   raw.translated_from ?? null,
        transcript_status: raw.transcript_status ?? null,
        transcript_lang:   raw.transcript_lang ?? null,
        transcript_note:   raw.transcript_note ?? null,
        reply_to:      raw.reply_to ?? null,
    };
}

/** A fresh id for one outgoing message (see sendReply's client_msg_id). */
export function newClientMsgId(): string {
    try {
        if (typeof crypto !== "undefined" && "randomUUID" in crypto) return crypto.randomUUID();
    } catch { /* fall through */ }
    return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

export interface CustomerGlance {
    lead_score: number | null;
    collected: {currency: string; amount: number; orders: number}[];
    purchases?: {number: string | null; at: string | null; amount: number; currency: string; hub_id?: number | null}[] | null;
    purchases_truncated?: boolean;
}

export interface CommitmentHistoryItem {
    id: string;
    at: string;
    channel: string;
    source: "activity" | "reviewed_call";
    label: string;
    detail: string;
}

export type ContactConfirmation = {
    id: string; conversation_id: string; name: string; phone?: string | null;
    hub_name?: string | null; status: string; revision: string;
};

export const conversationsApi = {
    contactConfirmations: (offset: number) => get<{enabled: boolean; items: ContactConfirmation[]; more: boolean}>(
        '/admin/contact-confirmations?offset=' + offset
    ),
    retryContactConfirmation: (id: string, revision: string, useHub: boolean) => post<{ok: boolean}>(
        '/admin/contact-confirmations/' + encodeURIComponent(id) + '/retry',
        {revision, use_hub_contact: useHub},
    ),
    glance: (id: string, purchases = false) =>
        get<CustomerGlance | null>(`/admin/conversations/${encodeURIComponent(id)}/glance${purchases ? "?purchases=true" : ""}`),
    commitmentHistory: (id: string, signal: AbortSignal) =>
        get<{items: CommitmentHistoryItem[]}>(`/admin/conversations/${encodeURIComponent(id)}/commitment-history`, signal),
    /** Resolve a hub deep link (phone and/or order number) to a conversation id. */
    resolve: (key: string, ref?: string) =>
        get<{ conversation_id: string | null }>(
            `/admin/conversations/resolve?key=${encodeURIComponent(key)}${ref ? `&ref=${encodeURIComponent(ref)}` : ""}`),
    list: (params?: { mode?: string; status?: string }) => {
        const q = params
            ? "?" +
              new URLSearchParams(params as Record<string, string>).toString()
            : "";
        return get<ApiConversation[]>(`/admin/conversations${q}`);
    },
    get: (id: string) => get<ApiConversation>(`/admin/conversations/${id}`),

    /** One page of the inbox — whole PEOPLE, with every thread each has. */
    page: (p: InboxQuery & { limit: number; cursor?: string | null }, signal?: AbortSignal) => {
        const q = new URLSearchParams({ limit: String(p.limit) });
        if (p.cursor)                        q.set("cursor", p.cursor);
        if (p.queue && p.queue !== "all") q.set("queue", p.queue);
        if (p.owner && p.owner !== "all") q.set("owner", p.owner);
        if (p.tab && p.tab !== "all")        q.set("tab", p.tab);
        if (p.channel && p.channel !== "all") q.set("channel", p.channel);
        if (p.mode && p.mode !== "all")      q.set("mode", p.mode);
        if (p.tag)                           q.set("tag", p.tag);
        if (p.q && p.q.trim())               q.set("q", p.q.trim());
        return get<{ items: ApiConversation[]; next_cursor: string | null } | ApiConversation[]>(
            `/admin/conversations?${q.toString()}`, signal,
        ).then((res) =>
            // The API and web images deploy separately, sometimes a minute
            // apart. An API older than this client ignores `limit` and returns
            // the bare legacy array — take it as a single, final page rather
            // than failing, so deploy order can never blank the inbox.
            Array.isArray(res) ? { items: res, next_cursor: null } : res,
        );
    },

    /** Every inbox badge, counted by the server over ALL conversations. */
    paymentTransactions: (claim: string, filters: PaymentTransactionFilters) =>
        post<PaymentTransactionResults>(`/admin/conversations/payment-review/${encodeURIComponent(claim)}/transactions`, filters),
    linkPayment: (claim: string, orderId: number | null, previous?: number, filters?: PaymentTransactionFilters, linkVersion?: string | null) =>
        post<{ok: boolean}>(`/admin/conversations/payment-review/${encodeURIComponent(claim)}/link`,
            {order_id: orderId, previous: previous ?? null, ...(filters && { ...filters, from_picker: true }),
                ...(linkVersion && {link_version: linkVersion})}),
    markPaymentReport: (messageId: string, marked: boolean) =>
        post<{marked: boolean}>(`/admin/conversations/payment-review/${encodeURIComponent(messageId)}/report`, {marked}),
    paymentReview: (verify: boolean, before?: number, signal?: AbortSignal) =>
        get<{items: PaymentEvidence[]; incomplete: boolean; unchecked?:number | null; before: number | null}>(
            `/admin/conversations/payment-review?verify=${verify}${before ? "&before=" + before : ""}`, signal),
    summary: () => get<InboxSummary>(`/admin/conversations/summary`),
    repeatWork: () => get<{count: number; incomplete: boolean}>(`/admin/conversations/repeat-work`),
    pendingQuotations: () => get<{count: number; items: PendingQuotation[]}>(`/admin/conversations/pending-quotations`),
    completeQuotationReview: (id: string) =>
        post<{ok: boolean}>(`/admin/conversations/pending-quotations/${encodeURIComponent(id)}/complete`, {}),
    repeatPurchases: (id: string) => get<CustomerGlance | null>(`/admin/conversations/${encodeURIComponent(id)}/repeat-purchases`),

    /** The person-scoped journey ledger the Activity Log panel renders. */
    activity: (id: string, level?: "customer" | "technical", workspace = false) => {
        const query = new URLSearchParams();
        if (level) query.set("level", level);
        if (workspace) query.set("workspace", "true");
        const search = query.toString();
        return get<ApiActivity>(`/admin/conversations/${id}/activity${search ? "?" + search : ""}`);
    },

    /** Fetch ONE PAGE of the merged message + system-event timeline.
     *  Default: the newest 50 (plus the full event timeline). Pass `before`
     *  (the oldest loaded message's created_at) to page older messages in
     *  50s as the reader scrolls up — the thread never paints all at once. */
    messages: async (
        id: string,
        opts?: { before?: string; limit?: number },
        signal?: AbortSignal,
    ): Promise<Message[]> => {
        const qs = new URLSearchParams();
        if (opts?.before) qs.set("before", opts.before);
        if (opts?.limit) qs.set("limit", String(opts.limit));
        const raw = await get<ApiThreadItem[]>(
            `/admin/conversations/${id}/messages${qs.size ? `?${qs}` : ""}`, signal,
        );
        return raw.map(mapThreadItem);
    },

    intercept: (id: string) =>
        post<ApiConversation>(`/admin/conversations/${id}/intercept`, {}),
    release: (id: string) =>
        post<ApiConversation>(`/admin/conversations/${id}/release`, {}),
    pause: (id: string) =>
        post<ApiConversation>(`/admin/conversations/${id}/pause`, {}),
    transfer: (id: string, agentId: string) =>
        post<ApiConversation>(`/admin/conversations/${id}/transfer`, {
            agent_id: agentId,
        }),
    // Someone opened this chat: what it holds now is read, for the whole team.
    markRead: (id: string) =>
        post<{ ok: boolean }>(`/admin/conversations/${id}/read`, {}),
    // Ask the colleague holding a chat to hand it over; they accept or keep it.
    askHandover: (id: string) =>
        post<{ ok: boolean; already?: boolean }>(`/admin/conversations/${id}/handover-request`, {}),
    acceptHandover: (id: string, requestId: string) =>
        post<{ ok: boolean }>(`/admin/conversations/${id}/handover-request/accept`, { request_id: requestId }),
    declineHandover: (id: string, requestId: string) =>
        post<{ ok: boolean }>(`/admin/conversations/${id}/handover-request/decline`, { request_id: requestId }),
    // client_msg_id: one id per message — a repeated POST (double click, a
    // retry after a lost answer) returns the first send's result instead of
    // messaging the customer twice.
    sendReply: (id: string, text: string, replyTo?: string,
               extras?: { original_text?: string; original_lang?: string },
               clientMsgId?: string) =>
        post<Message>(`/admin/conversations/${id}/reply`, {
            text, reply_to: replyTo, ...(extras ?? {}),
            client_msg_id: clientMsgId ?? newClientMsgId(),
        }),
    // Reply-box translate toggle: English in, the customer's language out.
    translateReply: (id: string, text: string) =>
        post<{ text: string; lang: string | null }>(
            `/admin/conversations/${id}/translate-reply`, { text }),
    approveDraft: (id: string, text?: string) =>
        post<{ ok: boolean }>(`/admin/conversations/${id}/approve-draft`, {
            text: text ?? null,
        }),
    latestDraft: (id: string) =>
        get<{ draft: string | null }>(
            `/admin/conversations/${id}/latest-draft`,
        ),
    generateDraft: (id: string, keyPoints?: string, signal?: AbortSignal) =>
        req<{ draft: string }>(
            "POST", `/admin/conversations/${encodeURIComponent(id)}/generate-draft`,
            keyPoints === undefined ? {} : { key_points: keyPoints }, signal,
        ),
    addNote: (id: string, text: string) =>
        post<Message>(`/admin/conversations/${id}/note`, { text }),
    /** The thread's one team note (owner, 2026-11-15), edited in place. */
    teamNote: (id: string) =>
        get<TeamNote>(`/admin/conversations/${id}/team-note`),
    /** Replace it. `expectedAt` is the `at` the editor opened on: a colleague's
     *  edit in between is refused with 409 and their version. */
    saveTeamNote: (id: string, text: string, expectedAt: string | null) =>
        put<TeamNote>(`/admin/conversations/${id}/team-note`, { text, expected_at: expectedAt }),
    staffMemory: (id: string) =>
        get<StaffMemory>(`/admin/conversations/${id}/staff-memory`),
    saveStaffMemory: (id: string, text: string, hold: boolean, expectedVersion: string | null) =>
        put<StaffMemory>(`/admin/conversations/${id}/staff-memory`, {
            text, hold_payment_reminders: hold, expected_version: expectedVersion,
        }),
    /** Can a free-form reply go out right now? (Meta/WhatsApp 24h window.) */
    window: (id: string) =>
        get<{
            mode: "open" | "human_agent" | "closed" | "n/a";
            channel: string;
            last_inbound_at?: string | null;
            expires_at?: string | null;
            human_agent_until?: string | null;
            reason?: string;
        }>(`/admin/conversations/${id}/window`),
    /** Re-fetch an expired Meta attachment from the source and re-host it. */
    recoverMedia: (messageId: string) =>
        post<{ ok: boolean; media_url: string; media_type: string | null }>(
            `/admin/messages/${messageId}/recover-media`, {}),
    close: (id: string) =>
        post<{ ok: boolean }>(`/admin/conversations/${id}/release`, {}),
    clearHistory: (id: string) =>
        del<{ ok: boolean }>(`/admin/conversations/${id}/messages`),

    /** Where to answer this customer directly on the platform (the Facebook
     *  comment, the Instagram post, the Messenger thread in the Page inbox)
     *  once our own reply window has closed. `url` is "" when there is none. */
    directLink: (conversationId: string) =>
        get<{ url: string; channel: string }>(
            `/admin/conversations/${encodeURIComponent(conversationId)}/direct-link`,
        ),

    /** A fresh direct video URL for a page reel/video post, so the inbox can
     * play the commented-on reel inline (source URLs expire → fetched on play). */
    postVideo: (postId: string, channel?: string) =>
        get<{ video_url: string }>(
            `/admin/post-video/${encodeURIComponent(postId)}` +
            (channel ? `?channel=${encodeURIComponent(channel)}` : ""),
        ),

    /** A picture of the post that works NOW. The one stored with the comment
     *  is a signed Meta link that expires; 404 when the post has no picture. */
    postMedia: (postId: string, channel?: string) =>
        get<{ thumb: string; media_type: string; has_video: boolean; permalink: string }>(
            `/admin/post-media/${encodeURIComponent(postId)}` +
            (channel ? `?channel=${encodeURIComponent(channel)}` : ""),
        ),

    /** What Neema reads a post as — the product every comment under it is
     *  priced from — how, and why. `product` is null when not identified. */
    postIdentity: (postId: string, channel?: string) =>
        get<PostIdentity>(
            `/admin/posts/${encodeURIComponent(postId)}/product` +
            (channel ? `?channel=${encodeURIComponent(channel)}` : ""),
        ),

    /** The team's correction: "this post is actually X" (a name, alias or slug). */
    setPostIdentity: (postId: string, product: string, channel?: string) =>
        post<{ ok: boolean; product: string; slug: string }>(
            `/admin/posts/${encodeURIComponent(postId)}/product`,
            { product, channel: channel || "facebook" },
        ),

    /**
     * Upload a file (image / document / video / audio) from the agent's
     * device and send it to the customer via WABA.
     * Uses multipart/form-data — bypasses the JSON req() helper.
     */
    uploadMedia: async (
        convId: string,
        file: File,
        caption?: string,
        opts?: { voice?: boolean },
    ): Promise<Message> => {
        const token = await authToken();
        const form  = new FormData();
        form.append("file", file);
        if (caption) form.append("caption", caption);
        // A recording from the composer's microphone: the API re-encodes it
        // to the channel's voice-note format (services/audio_convert.py).
        if (opts?.voice) form.append("voice", "true");

        const res = await fetch(
            `${BASE}/admin/conversations/${convId}/upload-media`,
            {
                method: "POST",
                headers: token ? { Authorization: `Bearer ${token}` } : {},
                credentials: "include",
                body: form,
            },
        );
        if (res.status === 401) {
            if (typeof window !== "undefined") {
                delete (window as any).__neema_token;
                window.dispatchEvent(new CustomEvent("neema:session-expired"));
            }
            throw new Error("upload-media → 401: Session expired");
        }
        if (!res.ok) {
            const err = await res.text();
            throw new Error(`upload-media → ${res.status}: ${err}`);
        }
        return res.json();
    },

    /**
     * Send a media message by supplying an existing public URL
     * (e.g. already on S3 / CDN).
     */
    sendMediaUrl: (
        convId: string,
        media_url: string,
        media_type: "image" | "document" | "video" | "audio",
        caption?: string,
        filename?: string,
    ) =>
        post<Message>(`/admin/conversations/${convId}/reply-media`, {
            media_url,
            media_type,
            caption,
            filename,
        }),
};

// ── Agents ────────────────────────────────────────────────────────────────────

export interface ApiAgent {
    id: string;
    name: string;
    email: string;
    role: "admin" | "agent" | "readonly";
    is_available: boolean;
    is_superuser: boolean;
    active_convs: number;
    avatar_url: string | null;
    created_at: string;
    last_seen_at: string | null;
    custom_role_id:    string | null;
    custom_permissions: string[] | null;
    role_name:         string | null;
    role_color:        string | null;
    role_permissions:  string[] | null;
}

export const agentsApi = {
    list: () => get<ApiAgent[]>("/admin/agents"),
    create: (body: { name: string; email: string; password: string; role?: string }) =>
        post<ApiAgent>("/admin/agents", body),
    update: (id: string, body: Partial<ApiAgent> & { password?: string }) =>
        patch<ApiAgent>(`/admin/agents/${id}`, body),
    delete: (id: string) => del<{ ok: boolean }>(`/admin/agents/${id}`),
    setAvailable: (id: string, is_available: boolean) =>
        patch<ApiAgent>(`/admin/agents/${id}`, { is_available }),
    toggleAvailable: (id: string, is_available: boolean) =>
        patch<ApiAgent>(`/admin/agents/${id}`, { is_available }),
};

// ── Catalog ───────────────────────────────────────────────────────────────────

export interface ApiCatalogItem {
    // Local-table rows have `id`; hub-sourced rows carry `hub_product_id` instead.
    id?: string;
    hub_product_id?: number | null;
    available_qty?: number | null;
    sku: string;
    name: string;
    aliases?: string[];
    price: number;
    unit?: string | null;
    category: string | null;
    category_icon?: string | null;
    category_color?: string | null;
    description: string | null;
    in_stock: boolean;
    updated_at?: string;
    // Hub imagery + per-variant pricing (present for hub-sourced rows).
    image_url?: string | null;
    thumbnail_url?: string | null;
    price_kes?: number | null;
    price_usd?: number | null;
    product_type?: string | null;
    variants?: import("@/types").CatalogVariant[];
    price_min_kes?: number | null;
    price_max_kes?: number | null;
}

export interface CreateCatalogPayload {
    sku: string;
    name: string;
    price: number;
    unit?: string;
    category?: string;
    description?: string;
    aliases?: string[];
    in_stock?: boolean;
}

export const catalogApi = {
    list: (params?: { category?: string; search?: string }) => {
        const q = params
            ? "?" +
              new URLSearchParams(params as Record<string, string>).toString()
            : "";
        return get<ApiCatalogItem[]>(`/admin/catalog${q}`);
    },
    create: (p: CreateCatalogPayload) =>
        post<ApiCatalogItem>("/admin/catalog", p),
    update: (id: string, p: Partial<CreateCatalogPayload>) =>
        patch<ApiCatalogItem>(`/admin/catalog/${id}`, p),
    toggleStock: (id: string, in_stock: boolean) =>
        patch<ApiCatalogItem>(`/admin/catalog/${id}`, { in_stock }),
    delete: (id: string) => del<void>(`/admin/catalog/${id}`),
    /** Where the hub's prices disagree with themselves — rows to fix in the hub. */
    audit: () => get<ApiPriceAudit>("/admin/catalog/audit"),
};

export interface ApiPriceGap {
    name: string;
    category: string | null;
    kes: number;
    /** The hub's own USD row. */
    usd: number;
    /** KES ÷ rate — what USD should be if it is derived. */
    usd_expected: number;
    factor: number | null;
}

export interface ApiPriceAudit {
    currency_gaps: ApiPriceGap[];
    per_piece: { name: string; category: string | null; kes: number | null }[];
    checked: number;
    rate: number;
}

// ── Orders ────────────────────────────────────────────────────────────────────

export interface ApiOrder {
    id: string;
    wa_id: string;
    session_id: string | null;
    event_type: string | null;
    items: OrderItem[];
    subtotal: number;
    currency: string;
    status: "open" | "pending" | "confirmed" | "delivered" | "cancelled";
    payment_status: string;
    fulfillment_status: string;
    reply_text: string | null;
    channel: string;
    state: Record<string, unknown>;
    created_at: string;
    updated_at: string;
    contact_name?: string;
    contact_phone?: string;

    // ── Hub linkage ────────────────────────────────────────────────────────
    // All of these were ALREADY on the wire (the endpoint returns bare ORM
    // rows); the client simply never declared them, so every row showed
    // `#{id.slice(-6)}` — six digits of a creation timestamp — instead of the
    // real order number, and linked nowhere.
    hub_order_id?: number | null;
    hub_order_number?: string | null;
    hub_push_status?: string | null;
    hub_last_error?: string | null;
    hub_public_token?: string | null;
    hub_public_url?: string | null;
    /** What the HUB says. Distinct from `status`, which is our own triage flag. */
    hub_status?: string | null;
    hub_payment_status?: string | null;
}

export interface OrderItem {
    name: string;
    qty: number;
    unit: number;
    total: number;
    sku?: string;
}

export interface CheckoutAttentionItem {
    id: string;
    channel: string;
    state: "pending" | "refused" | "superseded" | "placed";
    tries: number;
    created_at: string;
    updated_at: string;
    conversation_id: string | null;
    name: string | null;
}

export const ordersApi = {
    list: (params?: { status?: string; wa_id?: string }) => {
        const q = params
            ? "?" +
              new URLSearchParams(params as Record<string, string>).toString()
            : "";
        return get<ApiOrder[]>(`/admin/orders${q}`);
    },
    get: (id: string) => get<ApiOrder>(`/admin/orders/${id}`),
    checkoutAttention: (cursor: string | null, signal: AbortSignal) =>
        get<{items: CheckoutAttentionItem[]; next_cursor: string | null}>(
            `/admin/orders/checkout-attention${cursor ? "?cursor=" + encodeURIComponent(cursor) : ""}`, signal),
    updateStatus: (
        id: string,
        status: string,
        payment_status?: string,
        fulfillment_status?: string,
    ) =>
        patch<ApiOrder>(`/admin/orders/${id}`, {
            status,
            payment_status,
            fulfillment_status,
        }),
};

// ── Stats ─────────────────────────────────────────────────────────────────────

export interface ApiStats {
    open_conversations: number;
    human_conversations: number;
    ai_conversations: number;
    active_agents: number;
    total_agents: number;
    total_revenue: number;
    total_orders: number;
    pending_orders: number;
    delivered_orders: number;
    confirmed_orders: number;
    cancelled_orders: number;
    in_stock_items: number;
    total_items: number;
    channel_breakdown: { channel: Channel; count: number; open: number }[];
}

export const statsApi = {
    overview: () => get<ApiStats>("/admin/stats"),
};

// Neema's threads whose customer's last real message never got an answer
// (owner, 2026-10-27) — they read as handled since Unread counts only threads
// a person holds, so this is the list for someone to follow up.
export interface UnansweredItem {
    conversation_id: string;
    name: string;
    channel: string;
    contact: string;
    said: string;
    at: string;
    days_waiting: number;
}

// The photo check (owner, 2026-10-29): every customer photo compared with what
// we sell. In shadow mode nothing changes for the customer; the owner marks
// each result right or wrong here before referrals go live.
export type PhotoVerdict = "ours" | "close" | "refer" | "not_product" | "unknown";

export interface PhotoCheckItem {
    id: string;
    conversation_id: string | null;
    name: string;
    channel: string;
    contact: string;
    photo_url: string | null;
    verdict: PhotoVerdict;
    reasons: string[];
    product: string | null;
    product_slug: string | null;
    match: "same" | "close" | "far" | null;
    ai_made: "likely" | "possible" | "unlikely" | null;
    extra_embroidery: boolean | null;
    mode: "shadow" | "live";
    acted: boolean;
    owner_mark: "right" | "wrong" | null;
    owner_note: string | null;
    at: string;
}

export interface PhotoChecks {
    mode: "shadow" | "live" | "off";
    days: number;
    counts: Record<PhotoVerdict, number>;
    marked: { right: number; wrong: number };
    items: PhotoCheckItem[];
}

// The conversation budget and bot shield (owner, 2026-11-04): what pacing
// WOULD do, record-only, for the owner to mark right or wrong.
export interface PacingItem {
    id: string;
    conversation_id: string | null;
    name: string;
    channel: string;
    contact: string;
    decision: string;
    label: string;
    reasons: string[];
    turns: number | null;
    progress: number | null;
    budget: number | null;
    bot_score: number | null;
    mode: string;
    owner_mark: "right" | "wrong" | null;
    owner_note: string | null;
    at: string;
}

export interface PacingReport {
    mode: string;
    days: number;
    counts: Record<string, number>;
    labels: Record<string, string>;
    marked: { right: number; wrong: number };
    items: PacingItem[];
}

export interface RecoveryJobResult {
    job: "cart_recovery" | "payment_followup" | "reengage" | "quote_follow_up";
    sent: number;
    waiting: number;
    settled: number;
    replied: number;
    converted: number;
    reply_rate: number | null;
    convert_rate: number | null;
}

export interface RecoveryResults {
    days: number;
    reply_hours: number;
    order_days: number;
    tracking_since: string | null;
    jobs: RecoveryJobResult[];
}

export interface SegmentsReport {
    as_of: string;
    customers: number;
    countries: { iso: string; name: string; customers: number; confirmed: number; inferred: number }[];
    unknown_market: number;
    confirmed_market: number;
    inferred_market: number;
    languages: { code: string; name: string; customers: number }[];
    channels: { channel: string; customers: number }[];
    quality?: { multi_channel: number; named: number; email_known: number;
                phone_evidence: number; phone_conflicts: number; unlinked_profiles: number };
    basis: { market: string; language: string; channel: string };
}

export const reportsApi = {
    /** Customers by market (confirmed apart from inferred), language and channel — counts only. */
    segments: () => get<SegmentsReport>("/admin/reports/segments"),
    /** What each kind of follow-up achieved: sent, answered within 72 h, then ordered / paid. */
    recovery: (days = 30) => get<RecoveryResults>(`/admin/reports/recovery?days=${days}`),
    pacing: (days = 7, decision = "") =>
        get<PacingReport>(`/admin/reports/pacing?days=${days}${decision ? `&decision=${decision}` : ""}`),
    markPacing: (id: string, mark: "right" | "wrong" | null, note?: string) =>
        post<{ ok: boolean; id: string; owner_mark: string | null; owner_note: string | null }>(
            `/admin/reports/pacing/${id}/mark`, note === undefined ? { mark } : { mark, note }),
    photoChecks: (days = 7, verdict = "") =>
        get<PhotoChecks>(`/admin/reports/photo-checks?days=${days}${verdict ? `&verdict=${verdict}` : ""}`),
    markPhotoCheck: (id: string, mark: "right" | "wrong" | null, note?: string) =>
        post<{ ok: boolean; id: string; owner_mark: string | null; owner_note: string | null }>(
            `/admin/reports/photo-checks/${id}/mark`, note === undefined ? { mark } : { mark, note }),
    unanswered: (minAgeH = 24) =>
        get<{ count: number; min_age_h: number; items: UnansweredItem[] }>(
            `/admin/reports/unanswered?min_age_h=${minAgeH}`),
    /** The same list as a CSV file, saved by the browser. */
    downloadUnanswered: async (minAgeH = 24) => {
        const res = await fetch(`${BASE}/admin/reports/unanswered?min_age_h=${minAgeH}&format=csv`, {
            headers: await authHeaders(), credentials: "include",
        });
        if (!res.ok) throw new Error(`GET /admin/reports/unanswered → ${res.status}: ${await res.text()}`);
        const url = URL.createObjectURL(await res.blob());
        const a = document.createElement("a");
        a.href = url;
        a.download = "neema-unanswered.csv";
        a.click();
        setTimeout(() => URL.revokeObjectURL(url), 10_000);
    },
};

// ── Executive performance view (GET /api/admin/performance) ──────────────────
// Every metric says whether it is measured, partial or not yet measured;
// nothing is estimated. `previous` is the same metric on the window before.
export type ApiPerformanceStatus = "measured" | "partial" | "not_measured";

export interface ApiPerformanceMetric {
    label: string;
    status: ApiPerformanceStatus;
    value: number | null;
    unit: string;
    n: number | null;
    ci95: [number, number] | null;
    basis: string;
    caveat: string;
    /** What the metric needs before it can be measured (not_measured only). */
    instrumentation?: string;
    previous: number | null;
    trend: "up" | "down" | "flat" | null;
}

/** One proportion from a case-set run: k of n passed, with a Wilson interval. */
export interface ApiEvalProportion {
    k: number;
    n: number;
    p: number | null;
    ci95: [number, number] | null;
}

export interface ApiEvalRun {
    at: string;
    git: string;
    case_set: string;
    selection: string;
    cases: number;
    producer: string;
    turns: ApiEvalProportion;
    critical: ApiEvalProportion;
    language: ApiEvalProportion;
    figures: ApiEvalProportion;
}

export interface ApiPerformance {
    window_days: number;
    since: string;
    until: string;
    counts: { measured: number; partial: number; not_measured: number };
    metrics: Record<string, ApiPerformanceMetric>;
    eval_history: ApiEvalRun[];
}

export const getPerformance = (days = 7) =>
    get<ApiPerformance>(`/admin/performance?days=${days}`);

export const performanceApi = { get: getPerformance };

// Send the approved WhatsApp invite template to a customer's number, opening a
// WhatsApp thread with someone who reached us on Messenger/Facebook.
export const whatsappApi = {
    invite: (phone: string, name?: string) =>
        post<{ ok: boolean; wa_id: string }>("/admin/whatsapp-invite", { phone, name }),
};

/** What the transcriber drew out of a call (null until it has run). */
export interface CallInsights {
    intent?: string | null;
    products?: string[];
    /** Every price or amount mentioned, with currency and what it was for. */
    prices?: string[];
    objections?: string[];
    commitments?: string[];
    next_action?: string | null;
    follow_up_message?: string | null;
    sentiment?: string | null;
    /** The main language spoken, in English ("Swahili"). */
    language?: string | null;
}

/** One call row — the shape GET /admin/calls, GET /admin/calls/{id}, the
 *  `call_update` event and the thread's call pills all share (call_log.serialize). */
export interface ApiCall {
    id: string;
    call_id: string;
    wa_id: string | null;
    name: string | null;
    person_id?: string | null;
    conversation_id?: string | null;
    /** "whatsapp" | "messenger" (docs/CALLING_UX.md §2.0). Absent on older rows = WhatsApp. */
    channel?: string;
    /** The customer's handle on the call's channel: wa_id for WhatsApp, the PSID for Messenger. */
    external_id?: string | null;
    direction: string;         // inbound | outbound
    // ringing | answered | completed | missed | declined | callback | no_answer
    // | cancelled | failed  (legacy "ended" is mapped to completed server-side)
    status: string;
    audio_failed?: boolean;
    duration: number | null;
    agent_id?: string | null;
    agent_name: string | null;
    started_at: string | null;
    answered_at?: string | null;
    ended_at?: string | null;
    summary?: string | null;
    insights?: CallInsights | null;
    transcript_status?: string | null;  // none | recorded | queued | processing | done | failed:<reason> (legacy: pending, failed)
    /** transcript_status folded to its kind: none | recorded | queued | processing | done | failed. */
    transcript_state?: string | null;
    /** Why it failed, in words ("today's transcription budget is used up"). */
    transcript_failure?: string | null;
    /** The spoken language (ISO-639-1, "sw"). */
    transcript_lang?: string | null;
    /** Words were captured (false for a silent recording — nothing to open). */
    has_transcript?: boolean;
    has_recording?: boolean;
    /** WhatsApp voicemail arrived for this call (the audio is in the chat). */
    has_voicemail?: boolean;
    follow_up_open?: boolean;
    follow_up_done_at?: string | null;
    reviewed_at?: string | null;
    reviewed_by_agent_id?: string | null;
}

export interface ConversationCallPage {
    items: ApiCall[];
    next_cursor: string | null;
    total: number;
    with_summaries: number;
    can_review?: boolean;
}

export interface CallTranscriptResp {
    call_id: string;
    status: string;
    /** none | recorded | queued | processing | done | failed — `status` folded
     *  to its kind (legacy "pending" = queued, "failed:<reason>" = failed). */
    state?: string;
    /** When state is "failed": why, in words ("today's transcription budget is used up"). */
    failure?: string | null;
    transcript: string | null;
    summary: string | null;
    insights?: CallInsights | null;
    language: string | null;
    has_recording: boolean;
    recording_url: string | null;
}

/** A device's report of a call whose audio did not connect (no number, no audio). */
export interface CallAudioFailure {
    stage: "connect_guard" | "ended_before_audio" | "ice_failed" | "ice_lost" | "no_answer_sdp" | "mic" | "signalling" | "other";
    audio_setup_failed?: boolean;
    direction?: "inbound" | "outbound";
    connection?: string;
    ice?: string;
    gathering?: string;
    local?: Record<string, number>;
    remote?: Record<string, number>;
    pair?: string;
    relay_offered?: boolean;
    relay_errors?: number;
    seconds?: number;
    client: "web";
    platform?: string;
    network?: string;
}

export interface CallAudioReport {
    at?: string;
    call?: string;
    agent?: string;
    stage?: string;
    direction?: string;
    connection?: string;
    ice?: string;
    gathering?: string;
    local?: Record<string, number>;
    remote?: Record<string, number>;
    pair?: string;
    relay_offered?: boolean;
    relay_errors?: number;
    seconds?: number;
    client?: string;
    platform?: string;
    network?: string;
    reading?: string;
}
export interface CallAudioReports {
    count: number;
    by_reading: Record<string, number>;
    items: CallAudioReport[];
    relay: boolean;
}

export interface CallIceConfig {
    ice_servers: RTCIceServer[];
    /** Is OUR relay among the servers (not only the public fallback)? */
    relay?: boolean;
    record?: boolean;          // server kill switch for the browser recording
    transcribe?: boolean;      // Whisper is on (on-demand transcription works)
    auto_transcribe?: boolean; // …and runs by itself after every upload
    /** WhatsApp transcribes the call itself (opt-in on the server) — "Summary in a minute". */
    meta_transcription?: boolean;
    /** Which channels can take / place a call right now (same as GET /calls/channels). */
    channels?: CallChannels;
}

/** GET /admin/calls/channels — never offer a call the server says can't be placed. */
export interface CallChannelCaps { inbound: boolean; outbound: boolean; video?: boolean; sdp?: "answer" | "offer"; }
export interface CallChannels {
    whatsapp?: CallChannelCaps;
    messenger?: CallChannelCaps;
    instagram?: CallChannelCaps;
}
export type CallChannel = "whatsapp" | "messenger";

/** GET /calls/{id}/offer. Messenger sends no offer: `sdp` null + `offer_required`
 *  — the softphone builds the OFFER and posts it to /answer. */
export interface CallOfferResp { call_id: string; sdp: string | null; from: string; channel?: string; offer_required?: boolean; }
/** POST /calls/{id}/answer and /calls/connect. Messenger: Meta's SDP answer
 *  (`sdp`, `sdp_type: "answer"`) and maybe a renegotiation offer, at once. */
export interface CallSdpResp {
    ok: boolean;
    call_id: string;
    channel?: string;
    sdp?: string | null;
    sdp_type?: string | null;
    renegotiation?: string | { sdp_type?: string; sdp?: string } | null;
}

/** Whether a customer allowed business calls (WhatsApp needs it before we ring them).
 *  The fields after `permanent` come from Meta's own answer (docs/CALLING_UX.md §2.1)
 *  and are absent on older servers. */
export interface CallPermission {
    wa_id?: string | null;
    /** Messenger: "messenger" + the PSID in external_id (wa_id null). */
    channel?: string;
    external_id?: string | null;
    status: "granted" | "denied" | "requested" | "unknown";
    expires_at: string | null;
    permanent: boolean;
    /** Meta's view; null when Meta couldn't be reached. */
    meta_status?: "no_permission" | "temporary" | "permanent" | null;
    can_call?: boolean;
    can_request?: boolean;
    request_available_at?: string | null;
    calls_left_today?: number | null;
    /** WhatsApp removed the permission after 4 unanswered calls. */
    revoked?: boolean;
    unanswered_streak?: number;
    source?: "meta" | "store";
    /** When we asked (our store), if known. */
    requested_at?: string | null;
}

export interface CallPermissionRequestResp {
    ok: boolean;
    permission?: CallPermission;
    route?: "free_form" | "template" | "calling_optin" | null;
    /** They already allow calls permanently — nothing to ask: call. */
    already_permitted?: boolean;
}

/** The number's WhatsApp calling settings (GET /admin/calls/settings). */
export interface CallHoursDay { day_of_week: string; open_time: string; close_time: string; }
export interface CallHoliday { date: string; start_time: string; end_time: string; }
export interface CallSettings {
    status?: string | null;
    call_icon_visibility?: string | null;
    callback_permission_status?: string | null;
    call_hours?: {
        status?: string | null;
        timezone_id?: string | null;
        weekly_operating_hours?: CallHoursDay[];
        holiday_schedule?: CallHoliday[];
    } | null;
    voicemail?: { status?: string | null; triggers?: string[] | null; timeout_seconds?: number | null } | null;
    restrictions?: { type?: string; expiration?: number | string | null; [k: string]: unknown }[];
    last_settings_event?: { value?: unknown; at?: string } | null;
    last_restriction_event?: { reasons?: string[]; at?: string; value?: unknown } | null;
}
export interface CallSettingsPatch {
    status?: string;
    call_icon_visibility?: string;
    callback_permission_status?: string;
    call_hours?: Partial<NonNullable<CallSettings["call_hours"]>>;
    voicemail?: { status?: string; triggers?: string[]; timeout_seconds?: number };
}
export interface CallPermissionTemplate {
    configured: boolean;
    name: string | null;
    language: string | null;
    source: "env" | "app" | null;
    waba_configured: boolean;
    exists: boolean | null;
    status: string | null;
    category?: string | null;
    error?: { code?: string; reason?: string; action?: string } | null;
}

/** What to offer after a refused calling request (docs/CALLING_UX.md §2.1). */
export type CallErrorAction = "retry" | "request_permission" | "wait" | "admin" | "none";
export interface ApiErrorInfo {
    status: number | null;
    detail: string | null;
    /** Meta's error code as a string ("138006") or ours ("template_required"). */
    code: string | null;
    action: CallErrorAction | null;
    /** Every other field of the refusal body (request_available_at, route, …). */
    data: Record<string, unknown>;
}

// ── Reading a failed request ─────────────────────────────────────────────────
// req() throws `Error("POST /path → 409: {"detail": "…"}")`. The call flow
// branches on the status (409 permission / answered elsewhere, 410 over, 502
// Meta's reason) and shows the server's detail as the agent-facing words.

/** The HTTP status of a failed req(), or null when the request never got an answer. */
export function apiErrorStatus(e: unknown): number | null {
    const m = String((e as Error)?.message ?? e ?? "").match(/→ (\d{3}):/);
    return m ? Number(m[1]) : null;
}

/** The server's `detail` text of a failed req(), when it sent one. */
export function apiErrorDetail(e: unknown): string | null {
    const msg = String((e as Error)?.message ?? e ?? "");
    const i = msg.search(/→ \d{3}: /);
    if (i < 0) return null;
    const body = msg.slice(msg.indexOf(": ", i) + 2);
    try {
        const d = JSON.parse(body)?.detail;
        return typeof d === "string" ? d : null;
    } catch {
        // A proxy's HTML error page is not words an agent should read.
        const t = body.trim();
        return t && !t.startsWith("<") && t.length < 300 ? t : null;
    }
}

/** A failed req() in full: status, the sentence to show, and the structured
 *  `code` / `action` newer calling routes send (body or X-Neema-Reason). */
export function apiErrorInfo(e: unknown): ApiErrorInfo {
    const err = e as { status?: number; reason?: string | null; body?: Record<string, unknown> | null } | null;
    let body: Record<string, unknown> | null = err && typeof err === "object" && err.body ? err.body : null;
    if (!body) {
        const msg = String((e as Error)?.message ?? e ?? "");
        const i = msg.search(/→ \d{3}: /);
        if (i >= 0) {
            try {
                const b = JSON.parse(msg.slice(msg.indexOf(": ", i) + 2));
                if (b && typeof b === "object") body = b as Record<string, unknown>;
            } catch { /* not JSON */ }
        }
    }
    const str = (v: unknown) => (typeof v === "string" && v ? v : null);
    const code = str(body?.code) ?? (err && typeof err === "object" ? str(err.reason) : null);
    const act = str(body?.action);
    const actions: CallErrorAction[] = ["retry", "request_permission", "wait", "admin", "none"];
    return {
        status: (err && typeof err === "object" && typeof err.status === "number") ? err.status : apiErrorStatus(e),
        detail: apiErrorDetail(e),
        code,
        action: act && (actions as string[]).includes(act) ? act as CallErrorAction : null,
        data: body ?? {},
    };
}

/** True when a request failed for want of a connection (offline, reset, timed out). */
export function isNetworkError(e: unknown): boolean {
    if (typeof navigator !== "undefined" && navigator.onLine === false) return true;
    if (apiErrorStatus(e) !== null) return false;
    const msg = String((e as Error)?.message ?? "");
    return e instanceof TypeError || /timed out|Failed to fetch|NetworkError|network/i.test(msg);
}

const callPath = (callId: string) => `/admin/calls/${encodeURIComponent(callId)}`;

// WhatsApp + Messenger voice calling — the dashboard softphone's backend.
export const callsApi = {
    conversationHistoryAvailability: (conversationId: string, signal?: AbortSignal) =>
        get<{ has_calls: boolean }>(
            `/admin/conversations/${encodeURIComponent(conversationId)}/call-history/availability`, signal,
        ),
    conversationHistory: (conversationId: string, cursor?: string | null, signal?: AbortSignal) => {
        const q = new URLSearchParams();
        if (cursor) q.set("cursor", cursor);
        return get<ConversationCallPage>(
            `/admin/conversations/${encodeURIComponent(conversationId)}/call-history?${q}`, signal,
        );
    },
    markReviewed: (conversationId: string, callId: string) =>
        post<{ call_id: string; reviewed_at: string; reviewed_by_agent_id: string | null }>(
            `/admin/conversations/${encodeURIComponent(conversationId)}/call-history/${encodeURIComponent(callId)}/review`, {},
        ),
    /** Recent calls, newest first. `wa_id` narrows to one customer;
     *  `view: "follow_up"` to the missed / callback calls nobody returned yet. */
    list: (params: { wa_id?: string; psid?: string; channel?: CallChannel; view?: "follow_up"; limit?: number } = {}) => {
        const qs = new URLSearchParams();
        if (params.wa_id) qs.set("wa_id", params.wa_id.replace(/^\+/, ""));
        if (params.psid) qs.set("psid", params.psid);
        if (params.channel) qs.set("channel", params.channel);
        if (params.view) qs.set("view", params.view);
        if (params.limit) qs.set("limit", String(params.limit));
        const q = qs.toString();
        return get<ApiCall[]>(`/admin/calls${q ? `?${q}` : ""}`);
    },
    /** One call's current row — how a screen that lost its connection learns the truth. */
    get: (callId: string) => get<ApiCall>(callPath(callId)),
    openConversation: (callId: string) =>
        post<{ conversation_id: string }>(`${callPath(callId)}/conversation`, {}),
    iceConfig: () => get<CallIceConfig>("/admin/calls/ice-config"),
    /** Which channels can call right now (Messenger has a server switch). */
    channels: () => get<CallChannels>("/admin/calls/channels"),
    permission: (waId: string) =>
        get<CallPermission>(`/admin/calls/permission?wa_id=${encodeURIComponent(waId.replace(/^\+/, ""))}`),
    /** Messenger: Meta's messenger_call_permissions merged with our store. */
    messengerPermission: (psid: string) =>
        get<CallPermission>(`/admin/calls/permission?channel=messenger&psid=${encodeURIComponent(psid)}`),
    offer: (callId: string) =>
        get<CallOfferResp>(`${callPath(callId)}/offer`),
    /** WhatsApp: `sdp` is our answer. Messenger: `sdp` is our OFFER and the reply carries Meta's answer. */
    answer: (callId: string, sdp: string) =>
        post<CallSdpResp>(`${callPath(callId)}/answer`, { sdp }),
    /** Hang up, decline or cancel — the server decides which from where the call is. */
    terminate: (callId: string, reason?: "failed") =>
        post<{ ok: boolean; outcome?: string | null }>(`${callPath(callId)}/terminate`, reason ? { reason } : {}),
    /** What this device saw when a call's audio failed to connect. */
    diagnostics: (callId: string, body: CallAudioFailure) =>
        post<{ ok: boolean; reading?: string }>(`${callPath(callId)}/diagnostics`, body),
    audioReports: () => get<CallAudioReports>("/admin/calls-diagnostics?limit=30"),
    callback: (callId: string) =>
        post<{ ok: boolean }>(`${callPath(callId)}/callback`, {}),
    followUpDone: (callId: string) =>
        post<{ ok: boolean }>(`${callPath(callId)}/follow-up-done`, {}),
    connect: (to: string, sdp: string, name?: string) =>
        post<{ ok: boolean; call_id: string }>("/admin/calls/connect", { to, sdp, name }),
    /** Place a Messenger call with our offer: Meta's answer comes back at once. */
    connectMessenger: (psid: string, sdp: string, name?: string) =>
        post<CallSdpResp>("/admin/calls/connect", { channel: "messenger", psid, sdp, name }),
    requestPermission: (to: string, name?: string | null) =>
        post<CallPermissionRequestResp>("/admin/calls/request-permission", name ? { to, name } : { to }),
    /** Messenger's `calling_optin` request (Accept / Decline buttons). */
    requestMessengerPermission: (psid: string) =>
        post<CallPermissionRequestResp>("/admin/calls/request-permission", { channel: "messenger", psid }),
    /** Admin (manage_settings): the number's WhatsApp calling settings. */
    settings: () => get<CallSettings>("/admin/calls/settings"),
    /** Send only the fields that changed. */
    saveSettings: (patch: CallSettingsPatch) =>
        post<{ ok: boolean; sent: CallSettingsPatch; settings: CallSettings | null }>("/admin/calls/settings", patch),
    permissionTemplate: () => get<CallPermissionTemplate>("/admin/calls/permission-template"),
    createPermissionTemplate: (body: { name?: string; language?: string; body_text?: string } = {}) =>
        post<{ ok: boolean; name: string; language: string; id?: string; status: string }>("/admin/calls/permission-template", body),
    transcript: (callId: string) =>
        get<CallTranscriptResp>(`${callPath(callId)}/transcript`),
    transcribe: (callId: string) =>
        post<{ ok: boolean; status: string }>(`${callPath(callId)}/transcribe`, {}),
    /** Upload the recorded call audio (both sides mixed) on hangup. Multipart —
     *  bypasses the JSON req() helper, mirroring conversationsApi.uploadMedia. */
    uploadRecording: async (callId: string, blob: Blob): Promise<{ ok: boolean; will_transcribe?: boolean }> => {
        const token = await authToken();
        const form  = new FormData();
        form.append("file", blob, `${callId}.webm`);
        const res = await fetch(
            `${BASE}/admin/calls/${encodeURIComponent(callId)}/recording`,
            {
                method: "POST",
                headers: token ? { Authorization: `Bearer ${token}` } : {},
                credentials: "include",
                body: form,
            },
        );
        if (res.status === 401) {
            if (typeof window !== "undefined") {
                delete (window as any).__neema_token;
                window.dispatchEvent(new CustomEvent("neema:session-expired"));
            }
            throw new Error("recording → 401: Session expired");
        }
        if (!res.ok) {
            const err = await res.text();
            throw new Error(`recording → ${res.status}: ${err}`);
        }
        return res.json();
    },
};

// ── Attribution (which source/post drives leads + revenue) ───────────────────

export interface AttributionRow {
    source: string;
    post: string | null;
    post_title?: string | null;
    leads: number;
    orders: number;
    revenue: number;
    paid_revenue: number;
}

export interface ApiAttribution {
    sources: AttributionRow[];
    unattributed: { orders: number; revenue: number; paid_revenue: number };
    totals: { leads: number; orders: number; revenue: number };
}

export const attributionApi = {
    get: () => get<ApiAttribution>("/admin/attribution"),
};

// ── Profile ───────────────────────────────────────────────────────────────────

export const profileApi = {
    me: () => get<ApiAgent>("/admin/me"),
    update: (p: { name?: string; email?: string; password?: string }) =>
        patch<ApiAgent>("/admin/me", p),
};


// ── Custom Roles ──────────────────────────────────────────────────────────────

export interface CustomRole {
    id:          string;
    name:        string;
    description: string;
    color:       string;
    permissions: string[];
    protected:   boolean;
    created_at?: string;
}

export const rolesApi = {
    list:   ()                                     => get<CustomRole[]>("/admin/roles"),
    create: (r: Omit<CustomRole, "protected" | "created_at">) =>
                post<CustomRole>("/admin/roles", r),
    update: (id: string, r: Partial<Omit<CustomRole, "id" | "protected" | "created_at">>) =>
                patch<CustomRole>(`/admin/roles/${id}`, r),
    delete: (id: string)                           => del<{ ok: boolean }>(`/admin/roles/${id}`),
    assignToAgent: (agentId: string, roleId: string) =>
                patch<{ ok: boolean; permissions: string[] }>(
                    `/admin/agents/${agentId}/role`,
                    { custom_role_id: roleId }
                ),
};

// ── Data mappers (API → UI types) ─────────────────────────────────────────────

/** The inbox's server-side filters. Mirrors GET /admin/conversations. */
export interface PaymentReport {
    claim_id: string;
    conversation_id: string;
    at: string;
    quote?: string | null;
    linked_by_staff?: boolean;
    link_version?: string | null;
}

export interface PaymentTransactionFilters {
    reference: string;
    receipt: string;
}

export interface HubTransactionStatus {
    status?: string;
    approval?: string;
}

export interface PaymentTransaction {
    id: number;
    number: string;
    source: "web" | "whatsapp" | "chat_till" | "invoice" | "other";
    invoice?: string | null;
    at?: string | null;
    amount?: string | null;
    currency?: string | null;
    status?: string | null;
    selectable: boolean;
    match: "phone" | "receipt";
    hub_transaction?: HubTransactionStatus;
    report_reference?: boolean;
    after_report?: boolean;
}

export interface PaymentTransactionResults {
    state: "ok" | "no_phone" | "shared_phone" | "invalid_reference" | "receipt_matched" |
        "receipt_conflict" | "receipt_unmatched" | "receipt_unavailable" | "reference_conflict";
    orders: PaymentTransaction[];
    truncated: boolean;
}

export interface PaymentEvidence {
    hub_id?: number;
    claim_id?: string;
    reports?: PaymentReport[];
    linked_by_staff?: boolean;
    link_version?: string | null;
    suggestions?: {id: number; number: string}[];
    picker_linked?: boolean;
    hub_transaction?: HubTransactionStatus;
    review_state?: "awaiting" | "partial" | "cancelled" | "refunded" | "unavailable" | "receipt_needed";
    balance?: string;
    confirmed_at?: string;
    hub_checked_at?: string;
    hub_payment_pending?: boolean;
    order_progress?: {
        checkout_recorded_at?: string;
        payment_event_status?: "received" | "retrying" | "needs_review" | "applied" | "stale";
        payment_event_received_at?: string;
        next_retry_at?: string;
    };
    person: string;
    conversation_id: string;
    channel: string;
    name?: string;
    avatar_url?: string;
    country_iso?: string;
    at: string;
    products?: string[];
    methods?: string[];
    confirmed_amount?: string;
    fulfillment?: string;
    quote?: string | null;
    reference?: string | null;
    order?: string;
    amount?: string;
    currency?: string;
}

export interface InboxQuery {
    owner?: "all" | "human" | "yours" | "team" | "waiting";
    queue?: "all" | "needs" | "due" | "attention";
    tab?: "all" | "returning" | "repeat_work" | "unread" | "read" | "human" | "yours";
    channel?: string;
    mode?: string;
    tag?: string | null;
    q?: string;
}

/** GET /admin/conversations/summary — every badge, in the inbox's own units. */
export interface InboxSummary {
    returning?: number | null;
    total?: number; needs?: number; due?: number; attention?: number;
    owners?: { human: number; yours: number; team: number };
    /** conversations with an unread message (the Unread tab) */
    unread: number;
    /** human-held (Human tab, "N live", the sidebar badge) */
    human: number;
    /** human-held by me (Yours tab) */
    yours: number;
    /** unread MESSAGE totals — overall under "all", then per channel (older apps' chips) */
    unread_messages: Record<string, number>;
    /** unread CHATS — inbox rows under "all", then per channel (the chips:
     *  "5 chats not opened → 5"). Absent from an older server. */
    unread_chats?: Record<string, number>;
    /** every tag in use, not just those on loaded rows */
    tags: string[];
}

export function mapConversation(c: ApiConversation): Conversation {
    return {
        id: c.id,
        wa_id: c.wa_id,
        person_id: c.person_id ?? null,
        external_id: c.external_id ?? c.wa_id ?? null,
        name: c.name ?? null,
        contact_name: c.name ?? null,
        contact_phone: c.contact_phone ?? "",
        reported_phone: c.reported_phone,
        profile_updated_at: c.profile_updated_at,
        channel: (c.channel ?? "whatsapp") as Channel,
        intercept_mode: c.intercept_mode,
        lead_stage: c.lead_stage ?? null,
        follow_up_due: c.follow_up_due,
        customer_state: c.customer_state ?? null,
        language: c.language ?? null,
        status: c.status,
        last_message_preview: c.last_message_preview ?? "",
        last_message: c.last_message_preview ?? "",
        last_message_at: c.last_message_at ?? c.created_at,
        staff_reply_until: c.staff_reply_until ?? null,
        assigned_agent_id: c.assigned_agent_id,
        assigned_agent_name: c.assigned_agent_name ?? null,
        handover_request: c.handover_request ?? null,
        unread: c.unread ?? 0,
        staff_unanswered: c.staff_unanswered,
        unread_count: c.unread ?? 0,
        country_iso: c.country_iso,
        country:     c.country     ?? null,
        flag_url:    c.flag_url,
        tags:        c.tags        ?? [],
        // The server has always sent these; the mapper dropped them, so list
        // avatars fell back to initials and the repeat-buyer badge never showed.
        avatar_url:   c.avatar_url ?? null,
        orders_count: c.orders_count ?? 0,
        created_at:   c.created_at,
    };
}

export function mapAgent(a: ApiAgent): Agent {
    const permissions: string[] =
        a.custom_permissions ?? a.role_permissions ?? [];

    return {
        id: a.id,
        name: a.name,
        email: a.email,
        role: a.role,
        is_available: a.is_available,
        is_superuser: a.is_superuser,
        active_convs: a.active_convs,
        avatar_url: a.avatar_url,
        created_at: a.created_at,
        joined_at: a.created_at,
        last_seen_at: a.last_seen_at,
        permissions,
        custom_role_id:   a.custom_role_id   ?? null,
        custom_permissions: a.custom_permissions ?? null,
        role_name:        a.role_name        ?? null,
        role_color:       a.role_color       ?? null,
        role_permissions: a.role_permissions ?? null,
        department: "",
    };
}

export function mapCatalogItem(c: ApiCatalogItem): CatalogItem {
    return {
        // Hub rows have no local `id` — synthesise a stable one for React keys.
        id: c.id ?? String(c.hub_product_id ?? c.sku),
        sku: c.sku,
        name: c.name,
        aliases: c.aliases ?? [],
        price: c.price,
        unit: c.unit ?? "",
        category: c.category ?? "General",
        category_icon: c.category_icon ?? null,
        category_color: c.category_color ?? null,
        description: c.description ?? "",
        in_stock: c.in_stock,
        hub_product_id: c.hub_product_id ?? null,
        available_qty: c.available_qty ?? null,
        image_url: c.image_url ?? null,
        thumbnail_url: c.thumbnail_url ?? null,
        price_kes: c.price_kes ?? null,
        price_usd: c.price_usd ?? null,
        product_type: c.product_type ?? null,
        variants: c.variants ?? [],
        price_min_kes: c.price_min_kes ?? null,
        price_max_kes: c.price_max_kes ?? null,
    };
}

export function mapOrder(o: ApiOrder): Order {
    return {
        id: o.id,
        wa_id: o.wa_id,
        customer_name: o.contact_name ?? o.wa_id,
        contact_name: o.contact_name ?? o.wa_id,
        contact_phone: o.wa_id,
        channel: o.channel,
        items: (o.items ?? []).map((i) => ({
            catalog_item_id: i.sku ?? "",
            sku: i.sku ?? "",
            name: i.name,
            qty: i.qty,
            quantity: i.qty,
            unit: i.unit,
            unit_price: i.unit,
            total: i.total,
        })),
        total: o.subtotal,
        subtotal: o.subtotal,
        // "open" is a cart snapshot that was never an order. Calling it
        // "pending" is why the screen reads 277 pending of 284 — most of those
        // were never worked, and the label hid it.
        status: (o.status === "open" ? "pending" : o.status) as OrderStatus,
        hub_order_id: o.hub_order_id ?? null,
        hub_order_number: o.hub_order_number ?? null,
        hub_push_status: o.hub_push_status ?? null,
        hub_last_error: o.hub_last_error ?? null,
        hub_public_token: o.hub_public_token ?? null,
        hub_status: o.hub_status ?? null,
        hub_payment_status: o.hub_payment_status ?? null,
        payment: "mpesa" as PaymentMethod,
        currency: o.currency,
        created_at: o.created_at,
        notes: o.reply_text ?? undefined,
    };
}
