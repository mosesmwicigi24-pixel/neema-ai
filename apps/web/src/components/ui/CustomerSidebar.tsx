// CustomerSidebar.tsx
// CRM right-sidebar for the Conversations view.
// - Uses the same authHeaders() pattern as api.ts (window.__neema_token)
// - All edits PATCH /api/admin/customers/{wa_id} (crm.py)
// - onNameChange propagates name updates to parent conversations list
// - Open by default; can be minimised with the chevron toggle

import React, { useState, useEffect, useCallback, useRef } from "react";
import { createPortal } from "react-dom";
import { LatestRead } from "@/lib/inboxLists";
import { canEditProfile, editBlockedReason, tagsWith } from "@/lib/profileGuard";
import { CalendarClock, Gauge, GitBranch, Package, ReceiptText, Target, UserRound, X } from "lucide-react";
import { Avatar } from "@/components/ui/Avatar";
import { Btn } from "@/components/ui/Btn";
import {
    timeAgo,
    fmtDate,
    formatPhone,
    displayName,
    countryFlag,
} from "@/lib/utils";
import type { Conversation, Order } from "@/types";
import type { CustomerGlance } from "@/lib/api";
import { apiErrorDetail, whatsappApi, callsApi, askNeema, answerViaNeema, settingsApi, conversationsApi, type ApiCall, type CallPermission, type ApiActivityEvent } from "@/lib/api";
import { useWs } from "@/lib/websocket";
import { callStatus, fmtCallDuration, upsertCall, CALL_ICON_PATH, permissionLines, type PermTone } from "@/lib/callStatus";
import { lastCallBrief } from "@/lib/callCard";
import { useCallPresence, firstName } from "@/lib/callContext";
import { CHANNEL_CONFIG } from "@/lib/channels";
import type { CommitmentHistoryItem } from "@/lib/api";
import type { Channel } from "@/types";
import workspaceStyle from "./ContactWorkspace.module.css";
import { ActiveProductEvidence, type ActiveProductFocus } from "./ActiveProductEvidence";

// ─────────────────────────────────────────────────────────────────────────────
// Types
// ─────────────────────────────────────────────────────────────────────────────

// Canonical stages plus operator-added labels (Settings → pipeline stages).
// The `(string & {})` arm admits customs while keeping literal autocomplete.
export type LeadStage =
    | "new"
    | "contacted"
    | "qualified"
    | "proposal"
    | "negotiation"
    | "won"
    | "lost"
    | (string & {});

export interface CustomerChannel {
    channel: "whatsapp" | "messenger" | "instagram" | "email" | "sms";
    identifier: string;
    first_seen: string;
    last_seen: string;
    conversation_count: number;
}

// An order as rendered in the panel — hub-sourced (full history across POS,
// web and WhatsApp) or, as a fallback, a local WhatsApp order_event.
export interface PanelOrder {
    id: string;
    order_number?: string | null;
    status?: string | null;
    payment_status?: string | null;
    total?: number | null;
    subtotal?: number | null;
    currency_code?: string | null;
    created_at: string;
    items?: { name: string; qty?: number; quantity?: number; total?: number }[];
    source?: "hub" | "whatsapp";
}

export interface OpenOrder {
    id?: string;
    number?: string | null;
    total?: number | null;
    currency?: string | null;
    payment_status?: string | null;
    created_at?: string | null;
    age_days?: number | null;
    link?: string | null;
}

export interface CommercialSnapshot {
    stage?: string | null;
    stage_source?: string | null;
    customer_state?: { said?: string; label?: string | null; at?: string | null; source?: string | null } | null;
    hold?: { said?: string; label?: string | null; until?: string | null } | null;
    commitment?: { item?: string; age_min?: number; overdue?: boolean; escalation?: string | null } | null;
    open_order?: OpenOrder | null;
    interest?: string | null;
    deal_blocking?: string | null;
    cart_items?: number;
    paid_orders?: number;
    paid_total?: number;
    unpaid_orders?: number;
    unpaid_total?: number;
    currencies?: string[];
    orders_listed?: number;
    days_since_contact?: number | null;
    next_best_action?: { kind: string; action: string; reason: string } | null;
}

export interface CustomerProfile {
    orders_visible?: boolean;
    id: string;
    wa_id: string;
    name: string | null;
    name_confirmed: boolean;
    /** Where the name came from (services/names on the API). */
    name_info?: {
        name: string | null;
        source: string | null;
        label: string | null;
        level: string | null;
        kind: string;
        addressable: boolean;
        profiles: { source: string; label: string; name: string; kind: string; level: string }[];
    };
    email: string | null;
    phone: string | null;
    location: string | null;
    age: number | null;
    tags: string[];
    lead_stage: LeadStage;
    lead_stage_source?: "auto" | "manual" | null;
    suggested_lead_stage?: LeadStage;
    lead_source?: string | null;
    /** First-touch ad attribution captured from the webhook referral block. */
    ad_ref?: { headline?: string; ad_id?: string; source_type?: string;
               source_id?: string; source_url?: string; source?: string } | null;
    /** Who they are in the church: role/title + ministry/organization. */
    role?: string | null;
    organization?: string | null;
    orders?: PanelOrder[];
    orders_source?: "hub" | "whatsapp";
    hub_linked?: boolean;
    hub_customer_id?: number | null;
    hub_customer_name?: string | null;
    hub_contact?: HubContact | null;
    hub_contact_status?: HubContactStatus;
    contact_details?: Partial<Record<ContactDetailKey, string | null>>;
    captured_phones?: { number: string; verified: boolean; assumed?: boolean; source?: string | null }[];
    reported_contact?: { phone?: string; email?: string };
    lead_score: number;
    /** A phone we can actually reach them on, proven (WhatsApp or a
     *  deterministically-captured number) — scores 10, replacing "email known". */
    phone_verified?: boolean;
    can_undo_purchase_link?: boolean;
    purchase_links?: { phone: string; order: string; status: "linked" | "awaiting_whatsapp" | "review"; merge_id?: string | null }[];
    /** Items sitting in their cart right now — the strongest "call them today" signal. */
    cart_items?: number;
    /** The itemised score, computed server-side so the panel matches the ranking. */
    lead_score_breakdown?: { label: string; pts: number; max: number }[];
    /** Paid and unpaid kept apart (services/insights): confirmed spend is the
     *  paid total over the orders listed; open_order is the newest unpaid one
     *  inside the follow-up window. Absent on older API builds. */
    paid_orders?: number;
    paid_spent?: number;
    unpaid_orders?: number;
    unpaid_spent?: number;
    orders_listed?: number;
    open_order?: OpenOrder | null;
    /** How sure the purchase figures are, and the money per currency
     *  (services/purchase_history). `status`: the shop's record answered with
     *  orders ("ok"), answered with none ("none"), or could not be read
     *  ("unavailable" — then only orders placed through Neema are listed).
     *  Collected and open are never added across currencies. */
    purchase_history?: {
        status: "ok" | "none" | "unavailable";
        why?: string;
        partial?: boolean;
        truncated?: boolean;
        complete_lookup?: boolean;
        source?: "hub" | "neema_only";
        collected: { currency: string; amount: number; orders: number }[];
        /** `balance_unknown_*`: part-paid orders whose balance the shop's record
         *  does not state — never shown as the full order total owing. */
        open: { currency: string; amount: number; orders: number;
                balance_unknown_orders?: number; balance_unknown_order_total?: number }[];
        /** Numbers this history was read under that are not proven to be the customer's. */
        unverified_numbers?: number;
        cancelled_orders?: number;
    } | null;
    /** Fields a colleague confirmed in this panel; Neema does not overwrite them. */
    staff_confirmed?: string[];
    /** The commercial snapshot with ONE next best action, from recorded facts. */
    snapshot?: CommercialSnapshot | null;
    /** The institution behind the individual — the priest orders, the parish buys. */
    parish?: { id: string; name: string; location?: string | null } | null;
    channels: CustomerChannel[];
    merged_ids: string[];
    // Identity spine (real cross-channel data from the backend).
    person_id?: string | null;
    linked_identities?: {
        channel: string;
        external_id: string;
        display_name?: string | null;
        source?: string | null;
        confidence?: string | null;
        profile?: { name?: string; username?: string; locale?: string; account_id?: string; phone?: string };
    }[];
    total_orders: number;
    total_spent: number;
    avg_order_value?: number;
    tier?: "prospect" | "new" | "regular" | "loyal" | "vip" | "at_risk" | "unknown";
    tier_label?: string;
    buying_rhythm?: {
        days_since_last: number | null;
        avg_interval_days: number | null;
        history_complete?: boolean;
        cadence_label: string | null;
        overdue: boolean;
    };
    last_order_at: string | null;
    last_seen_at: string | null;
    first_seen_at: string | null;
    notes: string | null;
    created_at: string;
    country_iso: string | null;
    country: string | null;
    flag_url: string | null;
    /** Geography with provenance (services/geography): each attribute with its
     *  source and confidence, the decision, and whether the telephone country
     *  and the decision disagree. Absent on older API builds. */
    geo?: GeoView | null;
}

interface HubAddress {
    address_type: "shipping" | "billing" | "both";
    label?: string;
    address_line1?: string;
    address_line2?: string;
    city?: string;
    state_province?: string;
    postal_code?: string;
    country_code?: string;
    is_default: boolean;
}

interface HubContact {
    customer_number?: string;
    first_name?: string;
    last_name?: string;
    email?: string;
    phone?: string;
    company?: string;
    addresses: HubAddress[];
}

const hubContactMessages = {
    verification_required: "Link a verified phone to check for a Hub contact.",
    lookup_incomplete: "Hub could not complete the verified phone lookup.",
    no_match: "Hub has no contact for the verified phone.",
    multiple_matches: "More than one Hub contact matches the verified numbers.",
    details_unverified: "Hub contact details could not be verified against the linked phone.",
    access_restricted: "Hub did not grant access to this contact record.",
    unavailable: "Hub contact details are temporarily unavailable.",
};

type HubContactStatus = "available" | keyof typeof hubContactMessages;

interface GeoReading {
    value: string | null;
    label?: string | null;
    by?: string | null;
    source?: string | null;
    confidence?: string | null;
    confidence_label?: string | null;
    detail?: string | null;
    at?: string | null;
}

export interface GeoView {
    telephone_country?: GeoReading | null;
    probable_country?: GeoReading | null;
    confirmed_residence?: GeoReading | null;
    shipping_country?: GeoReading | null;
    city?: GeoReading | null;
    preferred_language?: GeoReading | null;
    decision?: (GeoReading & { country_iso?: string | null; country?: string | null; attribute?: string | null }) | null;
    discrepancy?: boolean;
    history?: unknown[];
}

/** "Kenya — what the customer said (High confidence)": the hover text for a
 *  geography reading, so the source and confidence are one hover away. */
function geoTitle(r: GeoReading | null | undefined, fallback?: string | null): string | undefined {
    if (!r) return fallback ?? undefined;
    const name = r.label ?? r.value ?? fallback ?? "";
    const parts = [r.source, r.confidence_label].filter(Boolean).join(" · ");
    return parts ? `${name} — ${parts}` : (name || undefined);
}

interface ProductionEnquiry {
    id: string;
    product_name: string | null;
    measurements: Record<string, string>;
    notes: string | null;
    location: string | null;
    status: "new" | "pushed" | "declined";
    hub_order_number: string | null;
    pushable: boolean;
}

export type CustomerProfileOverview = Pick<CustomerProfile,
    "name" | "phone" | "country" | "country_iso" | "lead_stage" | "lead_score">;

export type WorkspaceTab = "profile" | "insights" | "activity" | "lead-score";

export function ContactWorkspaceHeading({context}: {context: "Inbox" | "Calls"}) {
    return <header className={workspaceStyle.heading}>
        <h2><UserRound size={16} aria-hidden/> Contact workspace</h2>
        <span>{context} context</span>
    </header>;
}

function SidebarDetails({pinned, scrollRef, children}: {
    pinned: boolean;
    scrollRef: React.Ref<HTMLDivElement>;
    children: React.ReactNode;
}) {
    if (!pinned) return children;
    return <div ref={scrollRef} data-inbox-profile-scroll tabIndex={0}
        role="region" aria-label="Contact details and activity">{children}</div>;
}


interface Props {
    workspace?: {
        tab: WorkspaceTab;
        select: (tab: WorkspaceTab) => void;
        activity: React.ReactNode;
        latest?: { label: string; at: string | null };
        shortcut?: {label: string; detail?: string | null; tab: WorkspaceTab};
        contextIdentity?: React.ReactNode;
        compactProfile?: boolean;
        openPurchases?: () => void;
        hold?: import("@/lib/api").WorkspaceHold | null;
        quote?: import("@/lib/api").WorkspaceQuote | null;
        openQuote?: () => void;
    };
    conversation: Conversation;
    orders?: Order[];
    onToast: (msg: string, type?: "success" | "error" | "warning") => void;
    onClose?: () => void;
    /** Refresh the row and open thread after a saved stage or country change. */
    onFactsChange?: () => void;
    /** Called after a successful name save so parent can update conv list */
    onNameChange?: (wa_id: string, newName: string) => void;
    /** Open this person's conversation on another channel (click a linked identity). */
    onOpenIdentity?: (channel: string, externalId: string) => void;
    /** Override root container width — pass "w-full" when used inside mobile drawer */
    className?: string;
    nameClassName?: string;
    compactWorkspace?: boolean;
    pinSummary?: boolean;
    /** Hide the built-in "Customer" header bar — useful when a parent drawer provides its own header */
    hideHeader?: boolean;
    /** Put text in the reply composer (never sends) — e.g. asking a Messenger
     *  customer for their WhatsApp number so we can call them there. */
    onPrefillReply?: (text: string) => void;
    /** Leave out the Activity tab — on desktop the activity log beside the
     *  thread shows the same events (owner, 2026-11-09: no repeat). */
    hideActivityTab?: boolean;
    hideNeemaTools?: boolean;
    canSeeOrders?: boolean;
    canCorrectActiveProduct?: boolean;
    initialTab?: "profile" | "activity";
    onSummary?: (id: string, facts: CustomerGlance) => void;
    onOverview?: (profile: CustomerProfileOverview | null) => void;
    notesTarget?: HTMLElement | null;
}

// ─────────────────────────────────────────────────────────────────────────────
// Constants
// ─────────────────────────────────────────────────────────────────────────────

const STAGE_META: Record<
    string,
    {
        label: string;
        color: string;
        bg: string;
        dot: string;
    }
> = {
    new: {
        label: "New",
        color: "text-stone-500",
        bg: "bg-stone-100",
        dot: "bg-stone-400",
    },
    contacted: {
        label: "Contacted",
        color: "text-blue-600",
        bg: "bg-blue-50",
        dot: "bg-blue-500",
    },
    qualified: {
        label: "Qualified",
        color: "text-violet-600",
        bg: "bg-violet-50",
        dot: "bg-violet-500",
    },
    proposal: {
        label: "Proposal",
        color: "text-amber-600",
        bg: "bg-amber-50",
        dot: "bg-amber-500",
    },
    negotiation: {
        label: "Negotiating",
        color: "text-orange-600",
        bg: "bg-orange-50",
        dot: "bg-orange-500",
    },
    won: {
        label: "Won ✓",
        color: "text-emerald-700",
        bg: "bg-emerald-50",
        dot: "bg-emerald-500",
    },
    lost: {
        label: "Lost",
        color: "text-red-500",
        bg: "bg-red-50",
        dot: "bg-red-400",
    },
};

// Full English country name from an ISO-3166 alpha-2 code (BW -> Botswana).
// Uses the platform Intl.DisplayNames; prefers an explicit override (e.g. a
// user-entered country) and falls back to the raw code if unavailable.
const REGION_DISPLAY =
    typeof Intl !== "undefined" && "DisplayNames" in Intl
        ? new Intl.DisplayNames(["en"], { type: "region" })
        : null;
function countryFullName(
    iso: string | null | undefined,
    override?: string | null,
): string {
    const o = override?.trim();
    if (o) return o;
    if (!iso) return "";
    try {
        return REGION_DISPLAY?.of(iso.toUpperCase()) ?? iso.toUpperCase();
    } catch {
        return iso.toUpperCase();
    }
}

// Customer segment badge — a quick read of who you're talking to.
const TIER_META: Record<string, { label: string; cls: string; title: string }> = {
    vip:      { label: "VIP",      cls: "bg-amber-100 text-amber-800 border-amber-300",   title: "Top spender / very frequent buyer" },
    loyal:    { label: "Loyal",    cls: "bg-emerald-100 text-emerald-700 border-emerald-300", title: "Repeat customer" },
    regular:  { label: "Regular",  cls: "bg-sky-100 text-sky-700 border-sky-300",         title: "A few orders" },
    new:      { label: "New",      cls: "bg-stone-100 text-stone-600 border-stone-300",   title: "First order" },
    prospect: { label: "Prospect", cls: "bg-stone-50 text-stone-400 border-stone-200",    title: "No orders yet" },
    unknown:  { label: "History incomplete", cls: "bg-stone-100 text-stone-600 border-stone-300", title: "The available records do not establish purchase history" },
    at_risk:  { label: "At risk",  cls: "bg-red-100 text-red-700 border-red-300",         title: "Good customer who's gone quiet — worth a nudge" },
};

// Where a lead first found us (captured by the AI or set by an operator).
const SOURCE_META: Record<string, { label: string; icon: string }> = {
    facebook:  { label: "Facebook",  icon: "📘" },
    instagram: { label: "Instagram", icon: "📸" },
    tiktok:    { label: "TikTok",    icon: "🎵" },
    youtube:   { label: "YouTube",   icon: "▶️" },
    whatsapp:  { label: "WhatsApp",  icon: "💬" },
    referral:  { label: "Referral",  icon: "🤝" },
    walk_in:   { label: "Walk-in",   icon: "🚶" },
    website:   { label: "Website",   icon: "🌐" },
    google:    { label: "Google",    icon: "🔍" },
    other:     { label: "Other",     icon: "•" },
};

// ── Lead-pipeline stepper ────────────────────────────────────────────────────
// Horizontal gold stepper matched to the reference design. Displays the linear
// path New → Contacted → Qualified → Proposal → Won, with Lost as a faded
// terminal branch. (Negotiating stays a valid data stage; it maps onto Proposal
// for progress purposes — see stepState below.)
const PIPELINE_STAGES: LeadStage[] = [
    "new",
    "contacted",
    "qualified",
    "proposal",
    "won",
    "lost",
];
// Forward progression used to decide which nodes are already completed.
const PIPELINE_FORWARD: LeadStage[] = [
    "new",
    "contacted",
    "qualified",
    "proposal",
    "negotiation",
    "won",
];
// Goldenrod palette sampled from the reference photo.
const PIPE_GOLD = "#c89b3c"; // completed node outline/check, connectors, labels
const PIPE_GOLD_SOLID = "#a97c14"; // current (active) filled node + its label
const PIPE_IDLE = "#e7e5e4"; // not-yet-reached connector / node border
const PIPE_IDLE_TEXT = "#a8a29e"; // not-yet-reached label
const PIPE_LOST = "#f4cccc"; // Lost terminal border + connector (faded pink)
const PIPE_LOST_ICON = "#efa3a3"; // Lost ✕ icon
const PIPE_LOST_TEXT = "#e08a8a"; // Lost label

// Clean labels for the stepper (STAGE_META.won is "Won ✓" — drop the glyph
// here since the node circle already shows a checkmark).
const PIPE_LABEL: Record<string, string> = {
    new: "New",
    contacted: "Contacted",
    qualified: "Qualified",
    proposal: "Proposal",
    negotiation: "Negotiating",
    won: "Won",
    lost: "Lost",
};
const stageLabel = (s: LeadStage): string =>
    PIPE_LABEL[s] ?? (s.charAt(0).toUpperCase() + s.slice(1));

// Operator-added stages sit between Proposal and Won on every pipeline.
// Module-level cache so each sidebar open doesn't refetch.
let customStagesCache: string[] | null = null;

type StepState = "active" | "done" | "future";
function stepState(stage: LeadStage, active: LeadStage, forward: LeadStage[]): StepState {
    if (stage === active) return "active";
    if (stage === "lost") return "future"; // Lost is only ever active when current
    if (active === "lost") {
        // Customer is lost: everything up to Proposal is done, Won is skipped.
        return stage === "won" ? "future" : "done";
    }
    const a = forward.indexOf(active);
    const s = forward.indexOf(stage);
    return s > -1 && a > -1 && s < a ? "done" : "future";
}

// Channel label + brand colour for the cross-channel identities list.
const CH_META: Record<string, { label: string; color: string }> = {
    whatsapp: { label: "WhatsApp", color: "#25D366" },
    messenger: { label: "Messenger", color: "#0084FF" },
    facebook: { label: "Facebook", color: "#1877F2" },
    instagram: { label: "Instagram", color: "#E1306C" },
    email: { label: "Email", color: "#6366f1" },
    sms: { label: "SMS", color: "#64748b" },
};

const EDITABLE_CONTACT_DETAILS = [
    { key: "city", label: "City", maxLength: 120, placeholder: "Town or city" },
    { key: "delivery_location", label: "Delivery address", maxLength: 200, placeholder: "Delivery destination" },
] as const;
const CAPTURED_CONTACT_DETAILS = [
    { key: "address_line1", label: "Street address" },
    { key: "address_line2", label: "Address line 2" },
    { key: "region", label: "Region" },
    { key: "postal_code", label: "Postal code" },
    { key: "alternate_phone", label: "Alternate phone" },
] as const;
type EditableContactDetail = (typeof EDITABLE_CONTACT_DETAILS)[number]["key"];
type ContactDetailKey = EditableContactDetail | (typeof CAPTURED_CONTACT_DETAILS)[number]["key"];

function capturedPhoneSource(source?: string | null) {
    if (source === "mpesa_payment") return "M-Pesa payment";
    if (source?.endsWith("_capture")) {
        const channel = CH_META[source.slice(0, -"_capture".length)]?.label;
        return channel ? `Shared on ${channel}` : "Shared in chat";
    }
    return "On file";
}

// SVG channel icons
const CHANNEL_ICON_SVG: Record<string, { svg: string; bg: string }> = {
    whatsapp: {
        bg: "#25D366",
        svg: '<path d="M16 2C8.28 2 2 8.28 2 16c0 2.44.64 4.73 1.76 6.72L2 30l7.44-1.72A13.92 13.92 0 0016 30c7.72 0 14-6.28 14-14S23.72 2 16 2zm0 25.6a11.56 11.56 0 01-5.88-1.6l-.42-.26-4.42 1.02.98-4.3-.28-.44A11.6 11.6 0 014.4 16C4.4 9.6 9.6 4.4 16 4.4S27.6 9.6 27.6 16 22.4 27.6 16 27.6zm6.36-8.68c-.34-.18-2.02-.98-2.34-1.1-.32-.1-.54-.18-.78.18-.22.34-.88 1.1-1.08 1.32-.2.24-.4.26-.74.08-.34-.18-1.44-.52-2.74-1.66a10.3 10.3 0 01-1.9-2.32c-.2-.34-.02-.52.14-.7.16-.16.34-.42.52-.62.16-.22.22-.36.34-.6.1-.24.06-.44-.02-.62-.08-.18-.78-1.86-1.06-2.54-.28-.68-.56-.58-.78-.6-.2-.02-.42-.02-.66-.02s-.6.08-.92.44c-.32.34-1.2 1.16-1.2 2.84 0 1.66 1.22 3.28 1.4 3.5.16.22 2.42 3.7 5.86 5.18.82.36 1.46.56 1.96.72.82.26 1.56.22 2.16.14.66-.1 2.02-.82 2.3-1.62.28-.78.28-1.46.2-1.62-.1-.14-.32-.22-.66-.4z"/>',
    },
    messenger: {
        bg: "#0099FF",
        svg: '<path d="M16 2C8.27 2 2 7.93 2 15.2c0 3.82 1.6 7.25 4.2 9.72V30l4.88-2.68A14.5 14.5 0 0016 28.4c7.73 0 14-5.93 14-13.2S23.73 2 16 2zm1.38 17.78l-3.56-3.8-6.96 3.8L13.2 12l3.66 3.8L23.72 12l-6.34 7.78z"/>',
    },
    facebook: {
        bg: "#1877F2",
        svg: '<path d="M14.5 21v-6.5h2.2l.33-2.6h-2.53v-1.66c0-.75.2-1.26 1.28-1.26h1.37V6.6c-.24-.03-1.05-.1-2-.1-1.98 0-3.33 1.2-3.33 3.42v1.98H9.6v2.6h2.19V21h2.72z"/>',
    },
    instagram: {
        bg: "linear-gradient(45deg,#f09433,#e6683c,#dc2743,#cc2366,#bc1888)",
        svg: '<path d="M16 5.8c3.36 0 3.76.01 5.08.07 1.22.06 1.9.27 2.34.44.59.23 1.01.5 1.45.94.44.44.71.86.94 1.45.17.44.38 1.12.44 2.34.06 1.32.07 1.72.07 5.08s-.01 3.76-.07 5.08c-.06 1.22-.27 1.9-.44 2.34-.23.59-.5 1.01-.94 1.45-.44.44-.86.71-1.45.94-.44.17-1.12.38-2.34.44-1.32.06-1.72.07-5.08.07s-3.76-.01-5.08-.07c-1.22-.06-1.9-.27-2.34-.44-.59-.23-1.01-.5-1.45-.94-.44-.44-.71-.86-.94-1.45-.17-.44-.38-1.12-.44-2.34C5.81 19.76 5.8 19.36 5.8 16s.01-3.76.07-5.08c.06-1.22.27-1.9.44-2.34.23-.59.5-1.01.94-1.45.44-.44.86-.71 1.45-.94.44-.17 1.12-.38 2.34-.44C12.24 5.81 12.64 5.8 16 5.8m0-2.3c-3.42 0-3.85.01-5.19.08-1.34.06-2.25.28-3.05.6-.82.32-1.52.75-2.21 1.44-.69.69-1.12 1.39-1.44 2.21-.32.8-.54 1.71-.6 3.05C3.51 12.15 3.5 12.58 3.5 16s.01 3.85.08 5.19c.06 1.34.28 2.25.6 3.05.32.82.75 1.52 1.44 2.21.69.69 1.39 1.12 2.21 1.44.8.32 1.71.54 3.05.6 1.34.06 1.77.08 5.19.08s3.85-.01 5.19-.08c1.34-.06 2.25-.28 3.05-.6.82-.32 1.52-.75 2.21-1.44.69-.69 1.12-1.39 1.44-2.21.32-.8.54-1.71.6-3.05.06-1.34.08-1.77.08-5.19s-.01-3.85-.08-5.19c-.06-1.34-.28-2.25-.6-3.05-.32-.82-.75-1.52-1.44-2.21-.69-.69-1.39-1.12-2.21-1.44-.8-.32-1.71-.54-3.05-.6C19.85 3.51 19.42 3.5 16 3.5zm0 6.19a6.31 6.31 0 100 12.62A6.31 6.31 0 0016 9.69zm0 10.4a4.09 4.09 0 110-8.18 4.09 4.09 0 010 8.18zm8.01-10.65a1.47 1.47 0 100 2.94 1.47 1.47 0 000-2.94z"/>',
    },
    email: {
        bg: "#4d66b3",
        svg: '<rect x="3" y="6" width="18" height="14" rx="2" stroke="white" strokeWidth="1.5" fill="none"/><path d="M3 9l9 6 9-6" stroke="white" strokeWidth="1.5"/>',
    },
    sms: {
        bg: "#2c4e18",
        svg: '<path d="M8 12h.01M12 12h.01M16 12h.01M21 12c0 4.418-4.03 8-9 8a9.863 9.863 0 01-4.255-.949L3 20l1.395-3.72C3.512 15.042 3 13.574 3 12c0-4.418 4.03-8 9-8s9 3.582 9 8z" stroke="white" strokeWidth="1.5" fill="none"/>',
    },
};

function ChannelBadge({ channel }: { channel: string }) {
    const meta = CHANNEL_ICON_SVG[channel] ?? CHANNEL_ICON_SVG.sms;
    return (
        <span
            className="inline-flex items-center justify-center w-5 h-5 rounded-full flex-shrink-0"
            style={{ background: meta.bg }}
            title={channel}
        >
            <svg
                viewBox="0 0 24 24"
                className="w-3 h-3"
                fill="white"
                dangerouslySetInnerHTML={{ __html: meta.svg }}
            />
        </span>
    );
}

const BASE = process.env.NEXT_PUBLIC_API_URL ?? "/api";

// ─────────────────────────────────────────────────────────────────────────────
// Auth helper — mirrors api.ts authHeaders() pattern exactly
// ─────────────────────────────────────────────────────────────────────────────

async function crmHeaders(): Promise<HeadersInit> {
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
            /* not in browser context */
        }
    }
    return {
        "Content-Type": "application/json",
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
    };
}

async function crmReq<T>(
    method: string,
    path: string,
    body?: unknown,
    signal?: AbortSignal,
): Promise<T> {
    const headers = await crmHeaders();
    const res = await fetch(`${BASE}${path}`, {
        method,
        headers,
        credentials: "include",
        signal,
        ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    });
    if (!res.ok) {
        const err = await res.text();
        throw new Error(`${method} ${path} → ${res.status}: ${err}`);
    }
    if (res.status === 204) return undefined as T;
    return res.json();
}

// ─────────────────────────────────────────────────────────────────────────────
// Small sub-components
// ─────────────────────────────────────────────────────────────────────────────

function moneyLabel(value: number | null | undefined, currency: string | null | undefined) {
    if (value == null) return "—";
    const amount = value.toLocaleString(undefined, {maximumFractionDigits: 2});
    return currency && currency !== "?" ? `${currency.toUpperCase()} ${amount}` : `${amount} · Currency unavailable`;
}

const CONTACT_NAME_COLOR = "text-teal-800 dark:text-teal-200";

function scoreStyle(score: number) {
    if (score >= 70) return {bar: "bg-emerald-500", text: "text-emerald-800 dark:text-emerald-200"};
    if (score >= 40) return {bar: "bg-amber-500", text: "text-amber-800 dark:text-amber-200"};
    return {bar: "bg-stone-300", text: "text-stone-600 dark:text-stone-300"};
}

function ScoreBar({ score }: { score: number }) {
    const color = scoreStyle(score).bar;
    return (
        <div className="flex items-center gap-2">
            <div
                className="flex-1 h-1.5 rounded-full overflow-hidden"
                style={{ backgroundColor: "#f1f5f9" }}
            >
                <div
                    className={`h-full rounded-full transition-all duration-500 ${color}`}
                    style={{ width: `${score}%` }}
                />
            </div>
        </div>
    );
}

/** Ask-Neema (plan C5): the junior fetches — sizes, past orders, call context —
 *  so the human never digs. Read-only; nothing reaches the customer. */
/** The customer's timeline (slice 15): what happened to them — pickups,
 *  check-ins sent, orders, calls, deals, discoveries, stage moves, promised
 *  checks, holds — newest first, from the same ledger the conversation view's
 *  Activity log reads. Neema's own steps (searches, cards, cart edits) are
 *  the technical level, behind a toggle, folded when repeated. */
const TIMELINE_DOT: Record<string, string> = {
    escalated: "bg-amber-100 border-amber-300", flag: "bg-red-100 border-red-300",
    intercept: "bg-purple-100 border-purple-300", release: "bg-blue-100 border-blue-300",
    transfer: "bg-indigo-100 border-indigo-300", pause: "bg-stone-200 border-stone-400",
    checkin_sent: "bg-sky-200 border-sky-400", deal: "bg-emerald-100 border-emerald-300",
    promise: "bg-amber-100 border-amber-300", order: "bg-green-100 border-green-400",
    call: "bg-teal-100 border-teal-300", tool: "bg-lime-50 border-lime-300",
    geography: "bg-cyan-100 border-cyan-300", stage: "bg-violet-100 border-violet-300",
    commitment: "bg-orange-100 border-orange-300", customer_state: "bg-yellow-100 border-yellow-300",
};

function CustomerTimeline({ conversationId }: { conversationId: string }) {
    const [events, setEvents] = useState<ApiActivityEvent[]>([]);
    const [technical, setTechnical] = useState(false);
    const [loaded, setLoaded] = useState(false);
    useEffect(() => {
        let stale = false;
        setLoaded(false);
        conversationsApi
            .activity(conversationId)
            .then((r) => { if (!stale) { setEvents(r.events ?? []); setLoaded(true); } })
            .catch(() => { if (!stale) { setEvents([]); setLoaded(true); } });
        return () => { stale = true; };
    }, [conversationId]);
    const technicalCount = events.filter((e) => e.level === "technical").length;
    const shown = events.filter((e) => technical || e.level !== "technical").slice(0, 40);
    return (
        <Section
            title="Timeline"
            action={
                technicalCount > 0 ? (
                    <label
                        className="flex items-center gap-1 text-[10px] text-stone-500 cursor-pointer select-none"
                        title="Neema's own steps — searches, cards shown, cart edits, planned check-ins"
                    >
                        <input
                            type="checkbox"
                            checked={technical}
                            onChange={(e) => setTechnical(e.target.checked)}
                            className="accent-[#589b31]"
                        />
                        Neema's steps ({technicalCount})
                    </label>
                ) : undefined
            }
        >
            {!loaded ? (
                <p className="text-xs text-stone-400 text-center py-2">Loading…</p>
            ) : shown.length === 0 ? (
                <p className="text-xs text-stone-400 text-center py-2">Nothing on the timeline yet</p>
            ) : (
                <div className="space-y-0">
                    {shown.map((evt, i) => (
                        <div key={evt.id} className="flex gap-2 pb-2.5 relative">
                            {i < shown.length - 1 && (
                                <div className="absolute left-[6px] top-4 bottom-0 w-px bg-stone-100" />
                            )}
                            <div
                                className={`w-3.5 h-3.5 rounded-full border flex-shrink-0 mt-0.5 ${TIMELINE_DOT[evt.kind] ?? "bg-stone-100 border-stone-300"}`}
                                title={evt.level === "technical" ? "Neema's step" : undefined}
                            />
                            <div className="min-w-0">
                                <p className="text-[10px] font-medium leading-snug" style={{ color: "#1c2917" }}>
                                    {evt.label}
                                    {(evt.count ?? 1) > 1 && (
                                        <span className="ml-1 text-[10px] text-stone-400" title="Repeated steps folded into one line">
                                            ×{evt.count}
                                        </span>
                                    )}
                                </p>
                                {evt.detail && (
                                    <p className="text-[10px] mt-0.5 leading-snug break-words" style={{ color: "#8fa383" }}>
                                        {evt.detail}
                                    </p>
                                )}
                                <p className="text-[10px] text-stone-400 mt-0.5">{evt.at ? timeAgo(evt.at) : ""}</p>
                            </div>
                        </div>
                    ))}
                </div>
            )}
        </Section>
    );
}

export function AskNeemaBox({ conversationId }: { conversationId: string }) {
    const [q, setQ] = useState("");
    const [answer, setAnswer] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);

    const ask = async () => {
        const question = q.trim();
        if (!question || busy) return;
        setBusy(true);
        setAnswer(null);
        try {
            const r = await askNeema(conversationId, question);
            setAnswer(r.answer);
        } catch {
            setAnswer("Couldn't check right now — try again.");
        } finally {
            setBusy(false);
        }
    };

    return (
        <div className="mb-4 rounded-xl border border-stone-200 bg-white p-2.5">
            <div className="flex gap-1.5">
                <input
                    value={q}
                    onChange={(e) => setQ(e.target.value)}
                    onKeyDown={(e) => e.key === "Enter" && ask()}
                    placeholder="Ask Neema… “what were his sizes?”"
                    className="flex-1 text-xs rounded-lg px-2.5 py-1.5 border border-stone-200 focus:outline-none focus:ring-2 focus:ring-[#589b31]/40"
                />
                <button onClick={ask} disabled={busy || !q.trim()}
                        className="text-xs font-semibold px-3 py-1.5 rounded-lg text-white disabled:opacity-50"
                        style={{ backgroundColor: "#589b31" }}>
                    {busy ? "…" : "Ask"}
                </button>
            </div>
            {answer && (
                <div className="mt-2 text-xs text-[#1c2917] bg-[#f8faf6] border border-[#e8ede4] rounded-lg px-2.5 py-2 whitespace-pre-wrap">
                    {answer}
                </div>
            )}
        </div>
    );
}

/** Answer-via-Neema: type the confirmed FACTS; Neema delivers them to the
 *  customer in her own voice and language, and the thread stays in AI mode.
 *  This is how "let me confirm with the team" promises get kept. */
export function AnswerViaNeemaBox({ conversationId }: { conversationId: string }) {
    const [facts, setFacts] = useState("");
    const [status, setStatus] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);

    const send = async () => {
        const f = facts.trim();
        if (!f || busy) return;
        setBusy(true);
        setStatus(null);
        try {
            const r = await answerViaNeema(conversationId, f);
            setStatus(`Neema sent: “${r.sent}”`);
            setFacts("");
        } catch (e: unknown) {
            const msg = e instanceof Error ? e.message : "";
            setStatus(msg.includes("409") || msg.toLowerCase().includes("window")
                ? "Outside the messaging window — reply yourself when they next write."
                : "Couldn't send right now — try again.");
        } finally {
            setBusy(false);
        }
    };

    return (
        <div className="mb-4 rounded-xl border border-stone-200 bg-white p-2.5">
            <div className="flex gap-1.5">
                <input
                    value={facts}
                    onChange={(e) => setFacts(e.target.value)}
                    onKeyDown={(e) => e.key === "Enter" && send()}
                    placeholder="Team answer… “yes, we make it — KES 3,500, ~5 days”"
                    className="flex-1 text-xs rounded-lg px-2.5 py-1.5 border border-stone-200 focus:outline-none focus:ring-2 focus:ring-[#589b31]/40"
                />
                <button onClick={send} disabled={busy || !facts.trim()}
                        className="text-xs font-semibold px-3 py-1.5 rounded-lg text-white disabled:opacity-50"
                        style={{ backgroundColor: "#589b31" }}>
                    {busy ? "…" : "Neema delivers"}
                </button>
            </div>
            {status && (
                <div className="mt-2 text-xs text-[#1c2917] bg-[#f8faf6] border border-[#e8ede4] rounded-lg px-2.5 py-2 whitespace-pre-wrap">
                    {status}
                </div>
            )}
        </div>
    );
}

function Section({
    title,
    children,
    action,
    cardIcon,
}: {
    title: string;
    children: React.ReactNode;
    action?: React.ReactNode;
    cardIcon?: React.ReactNode;
}) {
    return (
        <section className={cardIcon
            ? "mb-3 rounded-xl border border-[#e4ebe6] bg-white p-3 dark:border-[#314359] dark:bg-[#101b30]"
            : "mb-5"}>
            <div className={cardIcon ? "mb-3 flex items-center justify-between gap-2" : "mb-2 flex items-center justify-between"}>
                <h3 className={cardIcon
                    ? "flex items-center gap-2 text-[11px] font-bold text-[#18332b] dark:text-[#f3faf6]"
                    : "text-[10px] font-bold uppercase tracking-widest text-[#334155]"}>
                    {cardIcon && <span className="grid size-7 shrink-0 place-items-center rounded-lg bg-[#eaf4ef] text-[#007761] dark:bg-[#1b3740] dark:text-[#75e5bd]">{cardIcon}</span>}
                    {title}
                </h3>
                {action}
            </div>
            {children}
        </section>
    );
}

function CommitmentHistory({conversationId}: {conversationId: string}) {
    const [items, setItems] = useState<CommitmentHistoryItem[]>([]);
    const [failed, setFailed] = useState(false);
    useEffect(() => {
        const controller = new AbortController();
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(6000)]);
        conversationsApi.commitmentHistory(conversationId, signal).then(
            result => { if (!controller.signal.aborted) setItems(result.items); },
            () => { if (!controller.signal.aborted) setFailed(true); },
        );
        return () => controller.abort();
    }, [conversationId]);

    if (!items.length && !failed) return null;
    return <Section title="Commitment history" cardIcon={<CalendarClock size={15} aria-hidden/>}>
        {failed ? <p className="text-xs text-slate-600 dark:text-slate-300">Commitment history is unavailable.</p>
            : <ul className="divide-y divide-slate-200 dark:divide-slate-700">
                {items.map(item => <li key={item.source + item.id} className="py-2 first:pt-0 last:pb-0">
                    <p className="text-xs font-semibold text-slate-900 dark:text-slate-100">{item.label}</p>
                    <p className="mt-1 text-xs text-slate-700 dark:text-slate-200">{item.detail}</p>
                    <p className="mt-1 text-[11px] text-slate-600 dark:text-slate-300">
                        {CHANNEL_CONFIG[item.channel as Channel]?.label ?? item.channel}
                        {" · "}{item.source === "reviewed_call" ? "Recording reviewed" : "Activity record"}
                        {" · "}<time dateTime={item.at}>{fmtDate(item.at)}</time>
                    </p>
                </li>)}
            </ul>}
    </Section>;
}

function InsightRows({ rows }: { rows: { label: string; value: React.ReactNode; title?: string }[] }) {
    return <dl className="divide-y divide-[#e4ebe6] dark:divide-[#314359]">
        {rows.map(({ label, value, title }) => (
            <div key={label} title={title} className="grid grid-cols-[minmax(0,2fr)_minmax(0,3fr)] items-start gap-2 py-2.5 first:pt-0 last:pb-0">
                <dt className="min-w-0 text-[10px] leading-relaxed text-[#536b63] dark:text-[#b2c7c2]">{label}</dt>
                <dd className="min-w-0 whitespace-pre-line break-words text-right text-xs font-semibold leading-relaxed tabular-nums text-[#18332b] dark:text-[#f3faf6]">{value}</dd>
            </div>
        ))}
    </dl>;
}

function EditableField({
    label,
    value,
    onChange,
    placeholder,
    reportedValue,
    phoneStatus,
    type = "text",
    maxLength,
    required,
    disabled,
}: {
    label: string;
    value: string;
    onChange: (v: string) => Promise<boolean>;
    placeholder?: string;
    reportedValue?: string;
    phoneStatus?: string;
    type?: string;
    maxLength?: number;
    required?: boolean;
    disabled?: boolean;
}) {
    const [editing, setEditing] = useState(false);
    const [draft, setDraft] = useState(value);
    const [saving, setSaving] = useState(false);
    useEffect(() => {
        if (!editing) setDraft(value);
    }, [editing, value]);
    const cancel = () => {
        setDraft(value);
        setEditing(false);
    };
    const save = async (event: React.FormEvent) => {
        event.preventDefault();
        if (disabled || saving || (required && !draft.trim())) return;
        setSaving(true);
        try {
            if (await onChange(draft.trim())) setEditing(false);
        } finally {
            setSaving(false);
        }
    };

    return (
        <div
            data-contact-field={label.toLowerCase()}
            className="grid grid-cols-[minmax(80px,1fr)_minmax(0,2fr)] items-start gap-3 border-b border-slate-100 py-2 last:border-0 dark:border-slate-700"
        >
            <span
                data-contact-field-label
                className="pt-0.5 text-xs font-medium leading-4 text-slate-600 dark:text-slate-300"
            >
                {label}
            </span>
            {editing ? (
                <form className="flex min-w-0 items-center gap-1" onSubmit={save}>
                    <input
                        aria-label={label}
                        type={type}
                        maxLength={maxLength}
                        required={required}
                        readOnly={saving}
                        value={draft}
                        autoFocus
                        onChange={(e) => setDraft(e.target.value)}
                        onKeyDown={(e) => {
                            if (e.key === "Escape" && !saving) cancel();
                        }}
                        className="min-w-0 flex-1 rounded px-2 py-1 text-base focus:outline-none focus:ring-1"
                        style={{
                            backgroundColor: "white",
                            border: "1px solid #b5da8b",
                            color: "#16270c",
                        }}
                        placeholder={placeholder}
                    />
                    <button type="submit" aria-label={`Save ${label}`} disabled={disabled || saving}
                        className="min-h-7 min-w-7 rounded text-[11px] font-semibold text-emerald-700 disabled:opacity-50 dark:text-emerald-300">
                        ✓
                    </button>
                    <button type="button" aria-label={`Cancel ${label}`} disabled={saving} onClick={cancel}
                        className="min-h-7 min-w-7 rounded text-[11px] text-slate-600 dark:text-slate-300">
                        ✕
                    </button>
                </form>
            ) : (
                <button type="button" aria-label={`Edit ${label}`} disabled={disabled}
                    onClick={() => setEditing(true)}
                    data-contact-field-value
                    className="min-w-0 break-words text-left text-xs leading-5 text-[#16270c] hover:underline dark:text-slate-100"
                >
                    {value || reportedValue || (
                        <span data-contact-placeholder className="text-slate-500 dark:text-slate-400">
                            {placeholder || "—"}
                        </span>
                    )}
                    {phoneStatus && <span className="block text-[10px] text-slate-600 dark:text-slate-300">{phoneStatus}</span>}
                    {reportedValue && <span className="block text-[10px] text-slate-600 dark:text-slate-300">
                        {value && <>{reportedValue} · </>}Shared in chat · Unverified
                    </span>}
                </button>
            )}
        </div>
    );
}

// ─────────────────────────────────────────────────────────────────────────────
// Calling — the last calls with this customer, and the "call on WhatsApp
// instead" sheet for a chat whose app can't call right now
// ─────────────────────────────────────────────────────────────────────────────

interface MetaSheetStyle { label: string; gradient: string; /** Behind white text (readable end of the gradient). */ ink: string; }

// Instagram has NO business calling API; Messenger has one, behind the server's
// switch (docs/CALLING_UX.md §1, §2.0). While a chat's app can't call, its Call
// button offers a WhatsApp call instead, styled in the platform's own look.
const META_CALL_SHEET: Record<string, MetaSheetStyle> = {
    messenger: { label: "Messenger", gradient: "linear-gradient(135deg, #0084FF 0%, #A033FF 100%)",
                 ink: "linear-gradient(135deg, #0066E0 0%, #8A1FEA 100%)" },
    facebook: { label: "Messenger", gradient: "linear-gradient(135deg, #0084FF 0%, #A033FF 100%)",
                ink: "linear-gradient(135deg, #0066E0 0%, #8A1FEA 100%)" },
    // White text never sits on the yellow end: it reads left-to-right over purple → pink.
    instagram: { label: "Instagram", gradient: "linear-gradient(45deg, #FEDA75 0%, #FA7E1E 25%, #D62976 50%, #962FBF 75%, #4F5BD5 100%)",
                 ink: "linear-gradient(90deg, #4F5BD5 0%, #962FBF 30%, #D62976 65%, #FA7E1E 100%)" },
};

/** Why this chat's app can't call — the sheet's first line. */
const cantCallWhy = (meta: MetaSheetStyle) => meta.label === "Messenger"
    ? "Messenger calling isn't switched on for Neema yet."
    : `${meta.label} doesn't let businesses take calls.`;

function MetaCallSheet({ meta, first, name, callDigits, busy, busyLabel, onCall, onAsk, onInvited, onToast, onClose }: {
    meta: MetaSheetStyle;
    first: string;
    name: string | null;
    callDigits: string;
    busy: boolean;
    busyLabel: string;
    onCall: () => void;
    onAsk?: (text: string) => void;
    onInvited: (phone: string) => void;
    onToast: (msg: string, type?: "success" | "error" | "warning") => void;
    onClose: () => void;
}) {
    const [phone, setPhone] = useState("");
    const [sending, setSending] = useState(false);
    const digits = phone.replace(/\D/g, "");
    // The same invite the "Invite to WhatsApp" chip sends (approved template,
    // wa.me fallback when the template can't go).
    const invite = async () => {
        if (digits.length < 7 || digits.length > 15) return onToast("Enter their WhatsApp number with the country code", "warning");
        setSending(true);
        try {
            await whatsappApi.invite(phone, name || "");
            onToast(`WhatsApp invite sent ✓ — you can call ${first} there`);
        } catch {
            const text = `Hello${first !== "them" ? " " + first : ""}, this is Bethany House. ` +
                "Continuing our chat here on WhatsApp so we can call you.";
            window.open(`https://wa.me/${digits}?text=${encodeURIComponent(text)}`, "_blank", "noopener");
        } finally { setSending(false); }
        onInvited(phone);
    };
    return (
        <div role="region" aria-label="Call on WhatsApp instead" className="mt-2 rounded-xl overflow-hidden"
            style={{ border: "1px solid #e2e8f0", backgroundColor: "#fff" }}>
            <div className="flex items-center justify-between pl-3 py-0.5 text-white"
                style={{ background: meta.ink, textShadow: "0 1px 2px rgba(0,0,0,0.35)" }}>
                <span className="text-xs font-bold">{meta.label}</span>
                <button type="button" onClick={onClose} aria-label="Close"
                    className="w-11 h-11 rounded-full flex items-center justify-center hover:bg-white/15">
                    <svg width={14} height={14} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2.4} strokeLinecap="round"><path d="M18 6L6 18M6 6l12 12" /></svg>
                </button>
            </div>
            <div className="px-3 py-3">
                <p className="text-xs leading-relaxed" style={{ color: "#1e293b" }}>
                    {cantCallWhy(meta)} Call {first} on WhatsApp instead.
                </p>
                {callDigits ? (
                    <>
                    <button type="button" onClick={onCall} disabled={busy}
                        className="mt-2.5 w-full h-11 rounded-lg text-xs font-semibold text-white inline-flex items-center justify-center gap-1.5 disabled:opacity-60"
                        style={{ backgroundColor: "#008069" }}>
                        <svg width={15} height={15} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" className="flex-shrink-0">
                            <path d={CALL_ICON_PATH.live} />
                        </svg>
                        {busy ? busyLabel : "Call on WhatsApp"}
                    </button>
                    <div className="mt-1 text-center text-[10px] tabular-nums" style={{ color: "#64748b" }}>+{callDigits}</div>
                    </>
                ) : (
                    <>
                        {onAsk && (
                            <button type="button"
                                onClick={() => onAsk(`Hi ${first !== "them" ? first : "there"}! We can't take calls here on ${meta.label} — could you share your WhatsApp number so we can call you there?`)}
                                className="mt-2.5 w-full h-11 rounded-lg text-xs font-semibold text-white"
                                style={{ background: meta.ink, textShadow: "0 1px 2px rgba(0,0,0,0.3)" }}>
                                Ask for their WhatsApp number
                            </button>
                        )}
                        <div className="mt-2.5 text-[10px] font-semibold uppercase tracking-wider" style={{ color: "#64748b" }}>
                            Have their number?
                        </div>
                        <div className="mt-1 flex gap-1.5">
                            <input type="tel" inputMode="tel" value={phone} onChange={(e) => setPhone(e.target.value)}
                                placeholder="+254…" aria-label="Their WhatsApp number"
                                className="flex-1 min-w-0 h-11 rounded-lg px-2 text-xs outline-none focus:ring-2 focus:ring-emerald-600"
                                style={{ border: "1px solid #cbd5e1", color: "#16270c" }} />
                            <button type="button" onClick={invite} disabled={sending}
                                className="h-11 px-3 rounded-lg text-xs font-semibold text-white disabled:opacity-60"
                                style={{ backgroundColor: "#008069" }}>
                                {sending ? "Sending…" : "Invite to WhatsApp"}
                            </button>
                        </div>
                    </>
                )}
            </div>
        </div>
    );
}

// Whether WhatsApp lets us call them, in Meta's own words (docs/CALLING_UX.md
// §2.1) — where the agent decides to call. Nothing when the server can't say.
const PERM_TONE: Record<PermTone, { color: string; d: string }> = {
    ok: { color: "#128C4B", d: "M20 6L9 17l-5-5" },
    wait: { color: "#A15C00", d: "M12 7v5l3 2M21 12a9 9 0 11-18 0 9 9 0 0118 0z" },
    bad: { color: "#C62828", d: "M12 9v4M12 17h.01M10.3 3.9L1.8 18a2 2 0 001.7 3h17a2 2 0 001.7-3L13.7 3.9a2 2 0 00-3.4 0z" },
    info: { color: "#57534e", d: "M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6l8-3z" },
};
function SidebarCallPermission({ waId, first, channel = "whatsapp" }: { waId: string; first: string; channel?: "whatsapp" | "messenger" }) {
    const ws = useWs();
    const [perm, setPerm] = useState<CallPermission | null>(null);
    const messenger = channel === "messenger";
    const load = useCallback(() => {
        (messenger ? callsApi.messengerPermission(waId) : callsApi.permission(waId))
            .then(setPerm).catch(() => { /* say nothing rather than guess */ });
    }, [waId, messenger]);
    useEffect(() => { load(); }, [load]);
    useEffect(() => {
        if (!ws) return;
        let t: ReturnType<typeof setTimeout> | null = null;
        const on = (e: { type?: string; wa_id?: string | null; channel?: string; external_id?: string | null }) => {
            const who = messenger ? (e?.channel === "messenger" ? e.external_id : null) : (e?.channel === "messenger" ? null : e?.wa_id);
            if (e?.type === "call_permission" && String(who || "").replace(/^\+/, "") === waId) {
                if (t) clearTimeout(t);
                t = setTimeout(load, 400);
            }
        };
        ws.on("event", on);
        return () => { ws.off("event", on); if (t) clearTimeout(t); };
    }, [ws, waId, load, messenger]);
    const lines = permissionLines(perm, first);
    if (!lines.length) return null;
    return (
        <ul className="mt-2 space-y-0.5" aria-label={`${messenger ? "Messenger" : "WhatsApp"} call permission`}>
            {lines.map((l) => (
                <li key={l.text} className="flex items-center gap-1.5 text-xs" data-permission-tone={l.tone} style={{ color: PERM_TONE[l.tone].color }}>
                    <svg width={13} height={13} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2.2}
                        strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" className="flex-shrink-0">
                        <path d={PERM_TONE[l.tone].d} />
                    </svg>
                    <span className="font-medium">{l.text}</span>
                </li>
            ))}
        </ul>
    );
}

// The last three calls with this customer — outcome in words, when, how long,
// and whether the team still owes them a call. Live: rows merge in place.
function SidebarCalls({ waId, psid }: { waId?: string; psid?: string }) {
    const ws = useWs();
    const [calls, setCalls] = useState<ApiCall[] | null>(null);
    const callsRef = React.useRef<ApiCall[] | null>(null);
    useEffect(() => { callsRef.current = calls; }, [calls]);
    const load = useCallback(() => {
        // This customer's calls on both apps we know them on.
        Promise.all([
            waId ? callsApi.list({ wa_id: waId, limit: 3 }) : Promise.resolve([] as ApiCall[]),
            psid ? callsApi.list({ psid, limit: 3 }) : Promise.resolve([] as ApiCall[]),
        ])
            .then(([a, b]) => {
                const seen = new Set<string>();
                const rows = [...(Array.isArray(a) ? a : []), ...(Array.isArray(b) ? b : [])]
                    .filter((r) => r && !seen.has(r.call_id) && (seen.add(r.call_id), true))
                    .sort((x, y) => (y.started_at ?? "").localeCompare(x.started_at ?? ""));
                setCalls(rows.slice(0, 3));
            })
            .catch(() => setCalls((c) => c ?? []));
    }, [waId, psid]);
    const isThem = useCallback((wa?: string | null, ext?: string | null, ch?: string | null) =>
        ch === "messenger" ? !!psid && ext === psid : !!waId && (wa || "").replace(/^\+/, "") === waId, [waId, psid]);
    useEffect(() => { load(); }, [load]);   // keyed by waId at the call site: a new customer starts empty
    useEffect(() => {
        if (!ws) return;
        let t: ReturnType<typeof setTimeout> | null = null;
        const soon = () => { if (t) clearTimeout(t); t = setTimeout(load, 600); };
        const on = (e: { type?: string; call?: ApiCall; call_id?: string; from?: string; channel?: string }) => {
            if (e?.type === "call_update" && e.call && isThem(e.call.wa_id, e.call.external_id, e.call.channel)) {
                const row = e.call;
                setCalls((prev) => (prev ? upsertCall(prev, row).slice(0, 3) : [row]));
            } else if (e?.type === "incoming_call" && isThem(e.from, e.from, e.channel)) {
                soon();   // they're ringing now — the row appears as "Ringing…"
            } else if ((e?.type === "call_ended" || e?.type === "call_answered")
                       && callsRef.current?.some((c) => c.call_id === e.call_id)) {
                soon();
            }
        };
        ws.on("event", on);
        return () => { ws.off("event", on); if (t) clearTimeout(t); };
    }, [ws, isThem, load]);

    if (!calls || calls.length === 0) return null;
    const owed = calls.some((c) => c.follow_up_open);
    // The newest call with a real brief — what the next person to talk to
    // this customer should know (summary, prices said, the next step).
    const briefed = calls.find((c) => lastCallBrief(c) !== null) ?? null;
    const brief = briefed ? lastCallBrief(briefed) : null;
    return (
        <div className="mt-3">
            <div className="flex items-center gap-1.5 mb-1">
                <span className="text-[10px] font-semibold uppercase tracking-wider" style={{ color: "#334155" }}>Calls</span>
                {owed && (
                    <span className="text-[10px] font-semibold rounded-full px-1.5 py-0.5" style={{ backgroundColor: "#fee2e2", color: "#b91c1c" }}>
                        Follow-up open
                    </span>
                )}
            </div>
            <ul className="space-y-0.5">
                {calls.map((c) => {
                    const st = callStatus(c);
                    return (
                        <li key={c.call_id} className="flex items-center gap-1.5 text-xs" style={{ minHeight: 24 }}>
                            <svg width={13} height={13} viewBox="0 0 24 24" fill="none" stroke={st.light} strokeWidth={2.2}
                                strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                                <path d={CALL_ICON_PATH[st.icon]} />
                            </svg>
                            <span className="font-semibold" style={{ color: st.light }}>{st.word}</span>
                            <span className="font-semibold" style={{ color: c.channel === "messenger" ? "#0066D6" : "#128C4B" }}>
                                · {c.channel === "messenger" ? "Messenger" : "WhatsApp"}
                            </span>
                            {c.has_voicemail ? <span className="font-semibold" style={{ color: "#A15C00" }}>· Voicemail</span> : null}
                            {c.duration ? <span style={{ color: "#64748b" }}>· {fmtCallDuration(c.duration)}</span> : null}
                            {c.agent_name ? <span className="truncate" style={{ color: "#64748b" }}>· {c.agent_name.split(" ")[0]}</span> : null}
                            <span className="ml-auto flex-shrink-0" style={{ color: "#94a3b8" }}>{c.started_at ? timeAgo(c.started_at) : ""}</span>
                            {c.follow_up_open && <span className="w-1.5 h-1.5 rounded-full flex-shrink-0" style={{ backgroundColor: "#dc2626" }} title="Follow-up open" />}
                        </li>
                    );
                })}
            </ul>
            {brief && briefed && (
                <div className="mt-1.5 rounded-lg px-2.5 py-2" style={{ backgroundColor: "#f3f8f1" }} data-last-call-brief>
                    <div className="text-[10px] font-semibold uppercase tracking-wider" style={{ color: "#128C4B" }}>
                        Last call{briefed.started_at ? ` · ${timeAgo(briefed.started_at)}` : ""}
                    </div>
                    <p className="text-xs leading-relaxed mt-0.5 line-clamp-4" style={{ color: "#1c2917" }}>{brief.summary}</p>
                    {brief.prices.length > 0 && (
                        <p className="text-[10px] leading-snug mt-1" style={{ color: "#334155" }}>
                            <span className="font-semibold">Prices: </span>{brief.prices.join(" · ")}
                        </p>
                    )}
                    {brief.next && (
                        <p className="text-[10px] leading-snug mt-0.5" style={{ color: "#334155" }}>
                            <span className="font-semibold">Next: </span>{brief.next}
                        </p>
                    )}
                </div>
            )}
        </div>
    );
}

/** The longest the profile read may hold: it includes the hub's history. */
const PROFILE_READ_MS = 20_000;

/** The customer as the inbox row knows them: name, number, channel, stage. */
function rowProfile(conversation: Props["conversation"], custId: string): CustomerProfile {
    return {
        id: custId,
        wa_id: custId,
        name: conversation.name ?? null,
        name_confirmed: false,
        email: null,
        phone: conversation.contact_phone || (conversation.channel === "whatsapp" && /^\+?[1-9]\d{6,14}$/.test(conversation.wa_id || "") ? conversation.wa_id : null),
        location: null,
        age: null,
        tags: [],
        lead_stage: conversation.lead_stage || "new",
        lead_score: 0,
        channels: [
            {
                channel: (conversation.channel as any) || "whatsapp",
                identifier: conversation.wa_id,
                first_seen: conversation.last_message_at,
                last_seen: conversation.last_message_at,
                conversation_count: 1,
            },
        ],
        merged_ids: [],
        linked_identities: [],
        total_orders: 0,
        total_spent: 0,
        last_order_at: null,
        last_seen_at: conversation.last_message_at,
        first_seen_at: conversation.last_message_at,
        notes: null,
        created_at: conversation.last_message_at,
        country_iso: (conversation as any).country_iso ?? null,
        country:     (conversation as any).country     ?? null,
        flag_url:    (conversation as any).flag_url    ?? null,
    } as CustomerProfile;
}

// ─────────────────────────────────────────────────────────────────────────────
// Main component
// ─────────────────────────────────────────────────────────────────────────────

// Keep writes ordered even when the operator leaves and reopens a customer's profile.
const stageWrites = new Map<string, Promise<boolean>>();

export function CustomerSidebar({
    conversation,
    orders = [],
    onToast,
    onClose,
    onNameChange,
    onFactsChange,
    onOpenIdentity,
    className,
    nameClassName,
    compactWorkspace,
    pinSummary = false,
    hideHeader,
    onPrefillReply,
    hideActivityTab,
    hideNeemaTools,
    canSeeOrders = false,
    canCorrectActiveProduct = false,
    initialTab = "profile",
    onSummary,
    onOverview,
    notesTarget,
    workspace,
}: Props) {
    // Presence only (who we're on a call with) — not the whole call state, so a
    // mute toggle or a device notice doesn't re-render this whole panel.
    const callCtx = useCallPresence();
    const [templateBusy, setTemplateBusy] = useState(false);
    const [callSheetOpen, setCallSheetOpen] = useState(false);
    const [localTab, setLocalTab] = useState<WorkspaceTab>(initialTab);
    const [commitmentContact, setCommitmentContact] = useState<string>();
    const activeTab = workspace?.tab ?? localTab;
    const setActiveTab = workspace?.select ?? setLocalTab;
    const pinnedScroll = useRef<HTMLDivElement>(null);
    useEffect(() => { pinnedScroll.current?.scrollTo({top: 0}); }, [activeTab]);
    const [profile, setProfile] = useState<CustomerProfile | null>(
        () => rowProfile(conversation, conversation.wa_id ?? conversation.external_id ?? ""));
    const [activeProduct, setActiveProduct] = useState<ActiveProductFocus | null>(null);
    const [clearingProduct, setClearingProduct] = useState(false);
    const productThread = useRef<string | null>(null);
    useEffect(() => {
        productThread.current = conversation.id;
        setClearingProduct(false);
        return () => { productThread.current = null; };
    }, [conversation.id]);
    useEffect(() => {
        const controller = new AbortController();
        setActiveProduct(null);
        void crmReq<{ focus: ActiveProductFocus | null }>("GET",
            `/admin/conversations/${encodeURIComponent(conversation.id)}/active-product`,
            undefined, controller.signal).then(result => {
                if (!controller.signal.aborted) setActiveProduct(result.focus);
            }).catch(() => {});
        return () => controller.abort();
    }, [conversation.id, conversation.last_message_at]);
    const clearActiveProduct = async () => {
        if (!canCorrectActiveProduct || !activeProduct?.revision || clearingProduct) return;
        const requestedThread = conversation.id;
        setClearingProduct(true);
        try {
            const result = await crmReq<{ focus: ActiveProductFocus | null }>("POST",
                `/admin/conversations/${encodeURIComponent(requestedThread)}/active-product/clear`,
                { expected_revision: activeProduct.revision });
            if (productThread.current === requestedThread) {
                setActiveProduct(result.focus);
                onToast("Product cleared for clarification");
            }
        } catch (error) {
            if (productThread.current === requestedThread) {
                onToast(apiErrorDetail(error) || "Couldn't clear the current product. Reopen the conversation to try again.", "error");
            }
        } finally {
            if (productThread.current === requestedThread) setClearingProduct(false);
        }
    };
    /** The full profile read: on its way, landed, or failed (the row's own
     *  identity shows in all three). */
    const [detail, setDetail] = useState<"loading" | "ready" | "failed">("loading");
    const [saving, setSaving] = useState(false);
    const [editNotes, setEditNotes] = useState<false | "profile" | "call">(false);
    const [noteDraft, setNoteDraft] = useState("");
    const [notesSaving, setNotesSaving] = useState(false);
    const notesBase = useRef("");
    const [pendingStage, setPendingStage] = useState<{ contact: string; stage: LeadStage } | null>(null);
    const [stageStatus, setStageStatus] = useState<{ contact: string; text: string } | null>(null);
    const [showMerge, setShowMerge] = useState(false);
    const [mergeQuery, setMergeQuery] = useState("");
    const [tagInput, setTagInput] = useState("");
    // Made-to-order enquiry pending on this conversation (measurement form).
    const [enquiry, setEnquiry] = useState<ProductionEnquiry | null>(null);
    const [pushing, setPushing] = useState(false);
    // Operator-added pipeline stages (global, Settings-backed).
    const [customStages, setCustomStages] = useState<string[]>(customStagesCache ?? []);
    const [stageEditorOpen, setStageEditorOpen] = useState(false);
    const [newStage, setNewStage] = useState("");
    useEffect(() => {
        if (customStagesCache !== null) return;
        settingsApi.getPipelineStages()
            .then((r) => { customStagesCache = r.stages; setCustomStages(r.stages); })
            .catch(() => { customStagesCache = []; });
    }, []);
    const saveCustomStages = async (stages: string[]) => {
        try {
            const r = await settingsApi.putPipelineStages(stages);
            customStagesCache = r.stages;
            setCustomStages(r.stages);
        } catch (e: any) {
            onToast?.(String(e?.message || "").includes("403")
                ? "Only an admin can change pipeline stages."
                : "Couldn't save pipeline stages.", "error");
        }
    };
    // Customs render between Proposal and Won, and count toward forward progress.
    const pipelineStages: LeadStage[] =
        ["new", "contacted", "qualified", "proposal", ...customStages, "won", "lost"];
    const pipelineForward: LeadStage[] =
        ["new", "contacted", "qualified", "proposal", "negotiation", ...customStages, "won"];

    // Customer key: wa_id for WhatsApp, else the channel-native handle (PSID /
    // IGSID). WhatsApp's wa_id IS its external_id, so this is wa_id there too.
    // Without this, Messenger/IG/FB contacts (wa_id === null) hit
    // /admin/customers/null and every edit silently reverts on reload.
    const custId = conversation.wa_id || conversation.external_id || "";
    const chParam = conversation.channel
        ? `?channel=${encodeURIComponent(conversation.channel)}`
        : "";

    // What the inbox row already says about this customer. It is on screen at
    // once; the profile read below adds the rest when it arrives.
    const rowRef = useRef(conversation);
    rowRef.current = conversation;
    const cbRef = useRef({ onSummary, onOverview });
    cbRef.current = { onSummary, onOverview };
    const profileRead = useRef<LatestRead | null>(null);
    profileRead.current ??= new LatestRead();
    /** The customer whose full profile (not just the row) is on screen. */
    const detailFor = useRef<string | null>(null);
    const who = custId + chParam;

    const loadProfile = useCallback(async () => {
        // One read at a time, with a limit: the profile waits on the hub's
        // purchase history, and a slow hub must not hold the panel.
        const read = profileRead.current!.start();
        const convId = rowRef.current.id;
        if (detailFor.current !== who) setDetail("loading");
        try {
            for (let pending = stageWrites.get(who); pending; pending = stageWrites.get(who)) {
                await pending;
                if (!profileRead.current!.isLatest(read.seq)) return;
            }
            const data = await crmReq<CustomerProfile>(
                "GET",
                `/admin/customers/${encodeURIComponent(custId)}${chParam}`,
                undefined,
                AbortSignal.any([read.signal, AbortSignal.timeout(PROFILE_READ_MS)]),
            );
            // A newer read, or another customer, owns the panel now.
            if (!profileRead.current!.isLatest(read.seq)) return;
            const history = data.purchase_history;
            const trusted = history?.source === "hub" && history.status === "ok" &&
                history.complete_lookup && history.unverified_numbers === 0 && !history.partial && !history.truncated;
            cbRef.current.onSummary?.(convId, {lead_score: data.lead_score, collected: trusted ? history.collected ?? [] : []});
            cbRef.current.onOverview?.({
                name: data.name, phone: data.phone, country: data.country, country_iso: data.country_iso,
                lead_stage: data.lead_stage, lead_score: data.lead_score,
            });
            detailFor.current = who;
            setProfile(data);
            setDetail("ready");
        } catch {
            if (!profileRead.current!.isLatest(read.seq) || read.signal.aborted) return;
            // A refresh that failed leaves the full profile already shown.
            if (detailFor.current === who) return;
            cbRef.current.onSummary?.(convId, {lead_score: null, collected: []});
            cbRef.current.onOverview?.(null);
            setProfile(rowProfile(rowRef.current, custId));
            setDetail("failed");
        }
    }, [custId, chParam, who]);

    // Profile writes can land after the message is shown. Refresh on the
    // person's revision without discarding the existing profile or edit draft.
    useEffect(() => {
        if (detailFor.current !== who) {
            setProfile(rowProfile(rowRef.current, custId));
            setEditNotes(false);
        }
        loadProfile();
        return () => profileRead.current?.cancel();
    }, [loadProfile, who, custId, conversation.profile_updated_at, conversation.contact_phone]);

    // ── Merge suggestions — evidence the system already holds ────────────────
    type MergeSug = { merge_with: string; name: string | null; phone: string | null;
                      country: string | null; channel_hint: string;
                      evidence: string[]; strength: "strong" | "possible" };
    const [mergeSugs, setMergeSugs] = useState<MergeSug[] | null>(null);
    useEffect(() => {
        if (!showMerge) { setMergeSugs(null); return; }
        let gone = false;
        (async () => {
            try {
                const r = await crmReq<{ suggestions: MergeSug[] }>(
                    "GET",
                    `/admin/customers/${encodeURIComponent(profile?.wa_id || custId)}/merge_suggestions${chParam}`,
                );
                if (!gone) setMergeSugs(r.suggestions ?? []);
            } catch {
                if (!gone) setMergeSugs([]);
            }
        })();
        return () => { gone = true; };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [showMerge]);

    const doMerge = useCallback(async (target: string) => {
        if (!target.trim()) return;
        // Merging is keyed by the profile's own id, which the row does not carry.
        if (!canEditProfile(detail) || detailFor.current !== who) {
            onToast(editBlockedReason(detail), "error");
            return;
        }
        try {
            await crmReq(
                "POST",
                `/admin/customers/${encodeURIComponent(profile?.wa_id || custId)}/merge${chParam}`,
                { merge_with: target.trim() },
            );
            onToast("Profiles merged successfully");
            setShowMerge(false);
            setMergeQuery("");
            loadProfile();
        } catch {
            onToast("Failed to merge profiles", "error");
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [profile?.wa_id, custId, chParam, loadProfile, onToast, detail, who]);

    const currentContact = useRef(who);
    currentContact.current = who;
    useEffect(() => {
        currentContact.current = who;
        return () => { currentContact.current = ""; };
    }, [who]);
    const savingContact = useRef(false);
    const patch = useCallback(
        async (updates: Partial<CustomerProfile> & Partial<Record<EditableContactDetail, string>> & { notes_base?: string }) => {
            if (!profile || savingContact.current) return false;
            // What is on screen is the inbox row, not this customer's profile:
            // its tags and notes are blanks, and its key may not be the
            // profile's. Nothing is written from it.
            if (!canEditProfile(detail) || detailFor.current !== who) {
                onToast(editBlockedReason(detail), "error");
                return false;
            }
            savingContact.current = true;
            setSaving(true);
            // Persist against the channel-native key (profile.wa_id is the shim
            // wa_id for non-WhatsApp contacts), with the channel so the backend
            // resolves the right person even before a shim User exists.
            try {
                await crmReq(
                    "PATCH",
                    `/admin/customers/${encodeURIComponent(custId)}${chParam}`,
                    updates,
                );
                if (currentContact.current !== who) return true;
                setProfile(latest => latest && ({
                    ...latest, ...updates,
                    contact_details: {
                        ...latest.contact_details,
                        ...Object.fromEntries(EDITABLE_CONTACT_DETAILS.flatMap(({ key }) =>
                            key in updates ? [[key, updates[key]]] : [])),
                    },
                }));
                void loadProfile();
                onToast("Saved");
                if ("country_iso" in updates || "country" in updates || "phone" in updates) onFactsChange?.();
                if ("name" in updates && updates.name) {
                    onNameChange?.(custId, updates.name);
                }
                return true;
            } catch {
                if (currentContact.current === who) onToast("Failed to save. Try again.", "error");
                return false;
            } finally {
                savingContact.current = false;
                setSaving(false);
            }
        },
        [profile, onToast, onNameChange, onFactsChange, custId, chParam, detail, who, loadProfile],
    );

    const saveStage = (stage: LeadStage) => {
        if (!canEditProfile(detail) || detailFor.current !== who) return;
        profileRead.current!.cancel();
        setPendingStage({ contact: who, stage });
        setStageStatus({ contact: who, text: "Saving stage…" });
        const previous = stageWrites.get(who) ?? Promise.resolve(true);
        const pending = previous.then(async () => {
            try {
                await crmReq("PATCH", `/admin/customers/${encodeURIComponent(custId)}${chParam}`, { lead_stage: stage });
                if (currentContact.current === who) setProfile(latest => latest && ({
                    ...latest, lead_stage: stage, lead_stage_source: "manual",
                }));
                return true;
            } catch {
                return false;
            }
        });
        stageWrites.set(who, pending);
        void pending.then(ok => {
            if (stageWrites.get(who) !== pending) return;
            stageWrites.delete(who);
            if (currentContact.current !== who) return;
            setPendingStage(null);
            setStageStatus({ contact: who, text: ok ? "Stage saved" : "Stage couldn’t be saved. Try again." });
            void loadProfile();
            if (ok) onFactsChange?.();
        });
    };

    // Pending made-to-order enquiry for this conversation (measurement form).
    useEffect(() => {
        let cancelled = false;
        (async () => {
            try {
                const r = await crmReq<{ enquiry: ProductionEnquiry | null }>(
                    "GET",
                    `/admin/production/conversation/${conversation.id}`,
                );
                if (!cancelled) setEnquiry(r.enquiry ?? null);
            } catch {
                if (!cancelled) setEnquiry(null);
            }
        })();
        return () => {
            cancelled = true;
        };
    }, [conversation.id]);

    const pushProduction = async () => {
        if (!enquiry) return;
        setPushing(true);
        try {
            const r = await crmReq<{ hub_order_number?: string }>(
                "POST",
                `/admin/production/${enquiry.id}/push`,
            );
            setEnquiry({ ...enquiry, status: "pushed", hub_order_number: r.hub_order_number ?? null });
            onToast(r.hub_order_number ? `Sent to production · ${r.hub_order_number}` : "Sent to production");
        } catch {
            onToast("Couldn't send to production", "error");
        } finally {
            setPushing(false);
        }
    };

    const declineProduction = async () => {
        if (!enquiry) return;
        const prev = enquiry;
        setEnquiry({ ...enquiry, status: "declined" });
        try {
            await crmReq("POST", `/admin/production/${enquiry.id}/decline`);
        } catch {
            setEnquiry(prev);
            onToast("Couldn't dismiss", "error");
        }
    };

    /** The customer's full profile is on screen (not just the inbox row). */
    const ready = canEditProfile(detail);
    const addTag = () => {
        if (!tagInput.trim() || !profile || !ready) return;
        patch({ tags: tagsWith(profile.tags, tagInput) });
        setTagInput("");
    };
    const removeTag = (tag: string) => {
        if (!profile || !ready) return;
        patch({ tags: profile.tags.filter((t) => t !== tag) });
    };

    // Prefer the hub-sourced order history (full purchase history across POS,
    // web AND WhatsApp) served on the profile; fall back to the local WhatsApp
    // orders list only when the profile hasn't provided one.
    // Until the server has said what this agent may see of the customer's
    // orders, the row alone does not open them: not while the profile is on
    // its way, and not when it failed.
    const showOrders = canSeeOrders && detail === "ready" && profile?.orders_visible !== false;
    const customerOrders: PanelOrder[] = !showOrders ? [] : (profile?.orders ??
        (orders.filter(
            (o) =>
                o.wa_id === conversation.wa_id ||
                o.contact_phone === conversation.wa_id,
        ) as unknown as PanelOrder[]));
    const collected = profile?.purchase_history?.collected ?? [];
    const collectedAmounts = collected.map(group => moneyLabel(group.amount, group.currency));
    const lastOrder = [...customerOrders].sort(
        (a, b) =>
            new Date(b.created_at).getTime() - new Date(a.created_at).getTime(),
    )[0];

    // The SERVER owns the score (it ranks the leads list on it). This hero used to
    // re-derive it with the old email-based formula and contradicted the breakdown
    // rendered further down the same panel.
    const computedScore = Math.min(100, Math.max(0, Math.round(profile?.lead_score ?? 0)));
    const scoreColor = detail === "ready" ? scoreStyle(computedScore).text : "";

    if (!profile) return null;

    const stageMeta = STAGE_META[profile.lead_stage] ?? STAGE_META.new;
    const senderId = conversation.external_id || conversation.wa_id;
    const contactPhone = [profile.phone, conversation.contact_phone, conversation.channel === "whatsapp" ? conversation.wa_id : null]
        .find((value) => {
            if (!value || !/^\+?[\d\s().-]+$/.test(value)) return false;
            const length = value.replace(/\D/g, "").length;
            return length >= 7 && length <= 15;
        });
    const contactCountry = countryFullName(profile.country_iso, profile.country);
    const flag = countryFlag(profile.country_iso);
    const showSenderId = senderId && senderId.replace(/^\+/, "") !== contactPhone?.replace(/\D/g, "");
    const channelProfiles = (profile.linked_identities ?? []).filter(({ profile: metadata }) =>
        metadata?.username || metadata?.locale || (metadata?.account_id && metadata.account_id !== senderId));
    const namedProfiles = new Map<string, Set<string>>();
    for (const { name, label } of profile.name_info?.profiles ?? []) {
        if (name) namedProfiles.set(name, new Set([...(namedProfiles.get(name) ?? []), label]));
    }
    for (const identity of profile.linked_identities ?? []) {
        const name = identity.profile?.name || identity.display_name;
        const label = CH_META[identity.channel]?.label || identity.channel;
        if (name) {
            const sources = namedProfiles.get(name) ?? new Set<string>();
            if (!sources.has(`${label} profile`)) sources.add(label);
            namedProfiles.set(name, sources);
        }
    }
    const additionalPhones = (profile.captured_phones ?? []).filter(({ number }) =>
        number.replace(/\D/g, "") !== contactPhone?.replace(/\D/g, ""));
    const capturedDetails = CAPTURED_CONTACT_DETAILS.flatMap(({ key, label }) => {
        const value = profile.contact_details?.[key];
        return value ? [{ label, value: key === "alternate_phone" ? formatPhone(value) : value }] : [];
    });
    const profileName = <>
        {profile.name || <span className="text-stone-400 italic font-normal">Unknown</span>}
        {profile.name_confirmed && <span className="ml-1 text-[10px] text-emerald-600 font-bold">✓</span>}
    </>;

    const contactWorkspace = !!workspace;
    const commitmentOpen = commitmentContact === conversation.id;
    const workspaceTabs: WorkspaceTab[] = hideActivityTab ? ["profile", "insights"] : ["profile", "insights", "activity"];
    if (contactWorkspace) workspaceTabs.push("lead-score");
    const identityHeader = (
        <div className="flex items-start gap-3 mb-3">
            {!compactWorkspace && <Avatar
                name={displayName(profile.name, profile.wa_id)}
                customerKey={conversation.person_id || conversation.id}
                src={conversation.avatar_url}
                size={44}
            />}
            <div className="flex-1 min-w-0">
                {!compactWorkspace && <div
                    className={`${pinSummary ? "text-lg leading-tight" : nameClassName ?? "text-sm"} ${CONTACT_NAME_COLOR} break-words font-bold`}
                >{profileName}</div>}
                {profile.name_info?.label && (
                    <div
                        className="text-[10px] text-stone-400 truncate"
                        title={(profile.name_info.profiles || [])
                            .map((p) => `${p.label}: ${p.name}`)
                            .join("\n")}
                    >
                        {profile.name_info.label}
                        {!profile.name_info.addressable && (
                            <span className="text-amber-600">
                                {" "}· not a personal name — Neema won't greet them by it
                            </span>
                        )}
                    </div>
                )}
                {!compactWorkspace && contactPhone && <div className="mt-1 break-words text-[11px] tabular-nums text-stone-600 dark:text-stone-300">
                    {formatPhone(contactPhone)}
                </div>}
                <div className="flex items-center gap-1.5 mt-1.5 flex-wrap">
                    <span
                        className={`inline-flex items-center gap-1 text-[10px] font-semibold px-1.5 py-0.5 rounded-full ${stageMeta.bg} ${stageMeta.color}`}
                    >
                        <span
                            className={`w-1.5 h-1.5 rounded-full ${stageMeta.dot}`}
                        />
                        {stageMeta.label}
                    </span>
                    {/* Country flag + ISO — the decided country; its source and
                        confidence on hover (services/geography) */}
                    {!compactWorkspace && profile.country_iso && (
                        <span
                            className="inline-flex items-center gap-1 text-[10px] text-emerald-700 dark:text-emerald-300 cursor-default select-none"
                            title={geoTitle(
                                profile.geo?.decision,
                                profile.country ?? profile.country_iso,
                            )}
                        >
                            <img
                                src={
                                    profile.flag_url ??
                                    `https://flagcdn.com/w20/${profile.country_iso.toLowerCase()}.png`
                                }
                                alt=""
                                onError={event => { event.currentTarget.hidden = true; }}
                                className="w-4 h-3 rounded-sm object-cover"
                            />
                            <span>
                                {countryFullName(
                                    profile.country_iso,
                                    profile.country,
                                )}
                            </span>
                        </span>
                    )}
                    {/* The telephone country, only when it differs from where the
                        customer is placed (a +973 number in Kenya): both facts stay
                        visible, and nothing is marked wrong. */}
                    {profile.geo?.discrepancy && profile.geo.telephone_country?.value && (
                        <span
                            className="inline-flex items-center gap-1 text-[10px] text-stone-400 cursor-default select-none"
                            title={geoTitle(profile.geo.telephone_country)}
                        >
                            <span>☎</span>
                            <span>
                                {countryFullName(
                                    profile.geo.telephone_country.value,
                                    profile.geo.telephone_country.label,
                                )}
                            </span>
                        </span>
                    )}
                    {saving && (
                        <span className="text-[10px] text-stone-400 animate-pulse">
                            saving…
                        </span>
                    )}
                </div>
            </div>
        </div>
    );
    const leadScore = <div className="mb-2">
        <div className="mb-1 flex justify-between">
            <span className="text-[10px] font-medium text-stone-600 dark:text-stone-300">Lead score</span>
            <span className={`text-[11px] font-semibold tabular-nums ${scoreColor}`}>
                {detail === "ready" ? `${computedScore}/100` : "—"}
            </span>
        </div>
        {detail === "ready" && <ScoreBar score={computedScore} />}
    </div>;
    const paidCount = showOrders ? profile.paid_orders : undefined;
    const compactProfile = !!workspace?.compactProfile;
    const collapsibleProfile = compactProfile;
    const ProfileTools = collapsibleProfile ? "details" : React.Fragment;
    const renderNotes = (location: "profile" | "call") => <Section title={location === "call" ? "Customer notes" : "Notes"}>
        {!ready ? (
            <p className="text-xs text-slate-500 dark:text-slate-400" data-profile-wait>
                {detail === "failed" ? "Retry loading the profile to see notes." : "Loading notes…"}
            </p>
        ) : editNotes === location ? (
            <form onSubmit={async (event) => {
                event.preventDefault();
                if (saving || notesSaving) return;
                setNotesSaving(true);
                try {
                    if (await patch({ notes: noteDraft, notes_base: notesBase.current })) setEditNotes(false);
                } finally {
                    setNotesSaving(false);
                }
            }}>
                <textarea aria-label="Internal customer notes" value={noteDraft}
                    onChange={event => setNoteDraft(event.target.value)} readOnly={notesSaving}
                    rows={4} autoFocus placeholder="Internal notes about this customer…"
                    className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900 dark:border-slate-600 dark:bg-slate-900 dark:text-slate-100" />
                <div className="mt-2 flex gap-2" data-note-actions>
                    <button type="submit" disabled={saving || notesSaving}>{notesSaving ? "Saving…" : "Save notes"}</button>
                    <button type="button" disabled={notesSaving} onClick={() => setEditNotes(false)}>Cancel</button>
                </div>
            </form>
        ) : (
            <button type="button" data-contact-note disabled={notesSaving} onClick={() => {
                if (!editNotes) {
                    notesBase.current = profile.notes ?? "";
                    setNoteDraft(notesBase.current);
                }
                setEditNotes(location);
            }} className="w-full min-h-10 whitespace-pre-wrap break-words rounded-lg border border-slate-200 bg-white px-3 py-2 text-left text-xs text-slate-900 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100">
                {profile.notes || <span className="text-slate-500 dark:text-slate-400">Add internal notes…</span>}
            </button>
        )}
    </Section>;
    const leadPipeline = <Section title="Lead Pipeline" cardIcon={<GitBranch size={15} aria-hidden/>}>
            {stageStatus?.contact === who && <p className="mb-2 text-xs text-slate-600 dark:text-slate-300" role="status">{stageStatus.text}</p>}
            {profile.lead_stage_source === "auto" && (
                <div className="text-[10px] text-violet-600 mb-1.5 flex items-center gap-1">
                    <span className="inline-flex items-center rounded px-1 py-0.5 bg-violet-50 border border-violet-200 font-semibold">
                        ✦ AI
                    </span>
                    set from the conversation — click any stage to override.
                </div>
            )}
            <div data-lead-pipeline className="flex items-center relative pb-5 px-0.5">
                {pipelineStages.flatMap((stage, i) => {
                    const state = stepState(
                        stage,
                        pendingStage?.contact === who ? pendingStage.stage : profile.lead_stage,
                        pipelineForward,
                    );
                    const isLost = stage === "lost";
                    const reached =
                        state === "done" || state === "active";

                    // Circle appearance per state
                    let circleStyle: React.CSSProperties;
                    if (state === "active") {
                        circleStyle = isLost
                            ? {
                                  backgroundColor: "#ef4444",
                                  borderColor: "#ef4444",
                                  color: "#ffffff",
                              }
                            : {
                                  backgroundColor:
                                      PIPE_GOLD_SOLID,
                                  borderColor: PIPE_GOLD_SOLID,
                                  color: "#ffffff",
                              };
                    } else if (state === "done") {
                        circleStyle = {
                            backgroundColor: "#ffffff",
                            borderColor: PIPE_GOLD,
                            color: PIPE_GOLD,
                        };
                    } else if (isLost) {
                        circleStyle = {
                            backgroundColor: "#ffffff",
                            borderColor: PIPE_LOST,
                            color: PIPE_LOST_ICON,
                        };
                    } else {
                        circleStyle = {
                            backgroundColor: "#ffffff",
                            borderColor: PIPE_IDLE,
                            color: "transparent",
                        };
                    }

                    // Label colour + weight per state
                    const labelColor =
                        state === "active"
                            ? isLost
                                ? "#ef4444"
                                : PIPE_GOLD_SOLID
                            : state === "done"
                              ? PIPE_GOLD
                              : isLost
                                ? PIPE_LOST_TEXT
                                : PIPE_IDLE_TEXT;

                    // Show ✕ for Lost, ✓ for reached forward nodes
                    const showCheck = reached && !isLost;
                    const showX =
                        isLost &&
                        (state === "active" ||
                            state === "future");

                    // Connector colour (segment before this node)
                    const connColor = isLost
                        ? PIPE_LOST
                        : reached
                          ? PIPE_GOLD
                          : PIPE_IDLE;

                    const els: React.ReactNode[] = [];
                    if (i > 0) {
                        els.push(
                            <div
                                key={`c-${stage}`}
                                className="flex-1 h-0.5 rounded-full"
                                style={{
                                    backgroundColor: connColor,
                                }}
                            />,
                        );
                    }
                    els.push(
                        <button
                            key={`n-${stage}`}
                            type="button"
                            onClick={() => saveStage(stage)}
                            disabled={!ready}
                            aria-current={state === "active" ? "step" : undefined}
                            title={stageLabel(stage)}
                            data-stage-state={state}
                            className="relative flex-shrink-0"
                        >
                            <span
                                className="flex items-center justify-center w-6 h-6 rounded-full border-2 transition-colors"
                                style={circleStyle}
                            >
                                {showCheck && (
                                    <svg
                                        viewBox="0 0 24 24"
                                        fill="none"
                                        stroke="currentColor"
                                        strokeWidth={3.5}
                                        className="w-3 h-3"
                                    >
                                        <path
                                            strokeLinecap="round"
                                            strokeLinejoin="round"
                                            d="M5 13l4 4L19 7"
                                        />
                                    </svg>
                                )}
                                {showX && (
                                    <svg
                                        viewBox="0 0 24 24"
                                        fill="none"
                                        stroke="currentColor"
                                        strokeWidth={3.5}
                                        className="w-3 h-3"
                                    >
                                        <path
                                            strokeLinecap="round"
                                            strokeLinejoin="round"
                                            d="M6 6l12 12M18 6L6 18"
                                        />
                                    </svg>
                                )}
                            </span>
                            <span
                                className={`absolute top-[26px] left-1/2 -translate-x-1/2 text-[10px] whitespace-nowrap ${
                                    state === "active"
                                        ? "font-bold"
                                        : "font-semibold"
                                }`}
                                style={{ color: labelColor }}
                            >
                                {stageLabel(stage)}
                            </span>
                        </button>,
                    );
                    return els;
                })}
            </div>
            {/* Operator-added stage labels — global, admin-saved */}
            {stageEditorOpen ? (
                <div className="mt-1.5 space-y-1.5">
                    {customStages.length > 0 && (
                        <div className="flex flex-wrap gap-1">
                            {customStages.map((s) => (
                                <span key={s}
                                    className="inline-flex items-center gap-1 text-[10px] rounded px-1.5 py-0.5 border"
                                    style={{ backgroundColor: "#fdf8ec", borderColor: "#e3cf9b", color: "#8a6d1f" }}>
                                    {s}
                                    <button
                                        onClick={() => saveCustomStages(customStages.filter((x) => x !== s))}
                                        className="text-stone-400 hover:text-red-500 ml-0.5">
                                        ×
                                    </button>
                                </span>
                            ))}
                        </div>
                    )}
                    <div className="flex gap-1">
                        <input
                            value={newStage}
                            onChange={(e) => setNewStage(e.target.value)}
                            onKeyDown={(e) => {
                                if (e.key === "Enter" && newStage.trim()) {
                                    saveCustomStages([...customStages, newStage.trim()]);
                                    setNewStage("");
                                }
                            }}
                            maxLength={18}
                            placeholder="Stage label (e.g. Sampling)…"
                            className="flex-1 text-[10px] rounded border border-stone-200 px-1.5 py-1 outline-none focus:border-amber-400"
                        />
                        <button
                            onClick={() => {
                                if (newStage.trim()) {
                                    saveCustomStages([...customStages, newStage.trim()]);
                                    setNewStage("");
                                }
                            }}
                            className="text-[10px] rounded px-2 py-1 font-semibold"
                            style={{ backgroundColor: "#a97c14", color: "#fff" }}>
                            Add
                        </button>
                        <button
                            onClick={() => setStageEditorOpen(false)}
                            className="text-[10px] rounded px-1.5 py-1 text-stone-400 hover:text-stone-600">
                            Done
                        </button>
                    </div>
                </div>
            ) : (
                <button
                    onClick={() => setStageEditorOpen(true)}
                    className="mt-1 text-[10px] font-semibold hover:underline"
                    style={{ color: "#c89b3c" }}>
                    + Add stage
                </button>
            )}
    </Section>;
    return (
        <div
            className={[
                className ?? "w-80 flex-shrink-0 flex flex-col overflow-hidden",
                contactWorkspace && workspaceStyle.sidebar,
            ].filter(Boolean).join(" ")}
            style={{
                backgroundColor: "#ffffff",
                ...(className ? {} : { borderLeft: "1px solid #e2e8f0" }),
            }}
        >
            {compactWorkspace && <header data-workspace-identity>
                <Avatar name={displayName(profile.name, profile.wa_id)}
                    customerKey={conversation.person_id || conversation.id} src={conversation.avatar_url} size={36}/>
                <div data-workspace-contact>
                    <h2 className={CONTACT_NAME_COLOR} title={profile.name || undefined}>{profileName}</h2>
                    {contactCountry && <div className="flex items-center gap-1.5">
                        {flag && <span aria-hidden>{flag}</span>}
                        <span>{contactCountry}</span>
                    </div>}
                    {contactPhone && <div className="tabular-nums">{formatPhone(contactPhone)}</div>}
                    {showSenderId && <div data-workspace-sender title={senderId}>Sender ID <span>{senderId}</span></div>}
                </div>
                <div data-workspace-score>
                    <span>Lead score</span>
                    <strong className={scoreColor}>{detail === "ready" ? `${computedScore}/100` : "—"}</strong>
                </div>
                <button type="button" aria-label="Close contact workspace" onClick={onClose} autoFocus>
                    <X size={18} aria-hidden/>
                </button>
            </header>}
            {pinSummary && <section data-inbox-pinned-profile aria-label="Customer summary">
                {identityHeader}
                {leadScore}
                {(paidCount ?? 0) > 0 && <span className="mb-2 inline-block rounded-full bg-amber-100 px-2 py-1 text-xs font-semibold text-amber-800 dark:bg-amber-950 dark:text-amber-200">Repeat customer</span>}
                {showOrders && <button type="button" data-pinned-purchases onClick={workspace?.openPurchases ?? (() => setActiveTab("insights"))}>
                    <strong>Purchase history</strong>
                    {profile.purchase_history?.status === "unavailable" ? <span>Hub status unavailable</span> :
                        paidCount != null && <span>{paidCount} paid {paidCount === 1 ? "order" : "orders"}
                            {!!collectedAmounts.length && " · " + collectedAmounts.join(" · ")}</span>}
                </button>}
            </section>}
            <SidebarDetails pinned={pinSummary} scrollRef={pinnedScroll}>
            {detail !== "ready" && (
                <div role="status" className="px-4 py-1.5 flex items-center gap-2 text-[10px]"
                    style={{ backgroundColor: detail === "failed" ? "#fffbeb" : "#f8fafc",
                             color: detail === "failed" ? "#92400e" : "#64748b",
                             borderBottom: "1px solid #e2e8f0" }}>
                    <span>{detail === "failed" ? "Couldn’t load the full profile" : "Loading the full profile…"}</span>
                    {detail === "failed" && (
                        <button type="button" className="font-semibold underline" onClick={() => loadProfile()}>Retry</button>
                    )}
                </div>
            )}
            {/* Header */}
            {!hideHeader && (
            <div
                className="px-4 py-3 flex items-center justify-between"
                style={{ borderBottom: "1px solid #e2e8f0" }}
            >
                <span
                    className="text-xs font-bold uppercase tracking-widest"
                    style={{ color: "#1e293b" }}
                >
                    Customer
                </span>
                <button
                    onClick={onClose}
                    title="Collapse sidebar"
                    className="text-stone-400 hover:text-stone-600 transition-colors"
                >
                    <svg
                        className="w-4 h-4"
                        fill="none"
                        stroke="currentColor"
                        viewBox="0 0 24 24"
                    >
                        <path
                            strokeLinecap="round"
                            strokeLinejoin="round"
                            strokeWidth={2}
                            d="M9 5l7 7-7 7"
                        />
                    </svg>
                </button>
            </div>
            )}

            {!pinSummary && compactProfile && activeTab === "profile" && workspace?.contextIdentity}
            {notesTarget && createPortal(renderNotes("call"), notesTarget)}
            {!pinSummary && workspace?.contextIdentity && activeTab !== "profile" ? workspace.contextIdentity :
            (pinSummary && activeTab !== "profile" ? null : <ProfileTools {...(collapsibleProfile ? {
                "data-customer-workspace-actions": true, hidden: activeTab !== "profile",
            } : {})}>
            {collapsibleProfile && <summary>Contact actions and call permissions</summary>}
            {/* Profile hero */}
            <div
                className="px-4 pt-4 pb-3"
                style={{ borderBottom: "1px solid #e2e8f0" }}
            >
                {!pinSummary && identityHeader}

                {!pinSummary && !compactWorkspace && leadScore}

                {/* Segment badge + buying rhythm — quick read while chatting */}
                {profile.tier && (
                    <div className="flex flex-wrap items-center gap-1.5 mt-2">
                        <span
                            title={TIER_META[profile.tier]?.title}
                            className={`inline-flex items-center text-[10px] font-semibold rounded px-1.5 py-0.5 border ${TIER_META[profile.tier]?.cls || ""}`}
                        >
                            {profile.tier_label || TIER_META[profile.tier]?.label}
                        </span>
                        {profile.buying_rhythm?.cadence_label && (
                            <span className="text-[10px] text-stone-500">
                                {profile.buying_rhythm.history_complete === false ? "Observed purchases " : "Buys "}{profile.buying_rhythm.cadence_label}
                            </span>
                        )}
                        {profile.buying_rhythm?.overdue && (
                            <span
                                title="Past their usual buying gap — a good moment to reach out"
                                className="inline-flex items-center text-[10px] font-semibold rounded px-1.5 py-0.5 border bg-amber-50 text-amber-700 border-amber-300"
                            >
                                ⏰ Overdue
                            </span>
                        )}
                    </div>
                )}

                <div className="flex flex-wrap gap-1 mt-2">
                    {(profile.channels || []).map((ch) => (
                        <button
                            key={ch.channel + ch.identifier}
                            type="button"
                            onClick={() => onOpenIdentity?.(ch.channel, ch.identifier)}
                            title={`Open ${ch.channel} conversation`}
                            className="inline-flex items-center gap-0.5 text-[10px] rounded px-1.5 py-0.5 capitalize cursor-pointer hover:brightness-95"
                            style={{
                                backgroundColor: "#f1f5f9",
                                border: "1px solid #b5da8b",
                                color: "#1e293b",
                            }}
                        >
                            <ChannelBadge channel={ch.channel} /> {ch.channel}
                        </button>
                    ))}
                    {(() => {
                        // A captured phone gives this customer a WhatsApp door even
                        // before their first WhatsApp message — one tap opens WhatsApp
                        // with a warm invite prefilled, continuing the chat there (where
                        // we can take payment). Shown only when no WhatsApp thread
                        // exists yet — otherwise the channel chip above opens it.
                        const digits = (profile.phone || "").replace(/\D/g, "");
                        const hasWaChannel = profile.channels.some(c => c.channel === "whatsapp") ||
                            profile.linked_identities?.some(identity => identity.channel === "whatsapp");
                        if (!hasWaChannel && digits.length >= 7 && digits.length <= 15) {
                            return (
                                <button
                                    type="button"
                                    onClick={async () => {
                                        try {
                                            await whatsappApi.invite(
                                                profile.phone || digits,
                                                profile.name || "",
                                            );
                                            onToast("WhatsApp invite sent ✓");
                                        } catch {
                                            // Fallback: open WhatsApp manually if the
                                            // template send fails (not configured, etc.).
                                            const first = (profile.name || "").trim().split(/\s+/)[0] || "";
                                            const invite =
                                                `Hello${first ? " " + first : ""}, this is Bethany House. ` +
                                                `Continuing our chat here on WhatsApp so we can finalise your order.`;
                                            window.open(
                                                `https://wa.me/${digits}?text=${encodeURIComponent(invite)}`,
                                                "_blank",
                                                "noopener",
                                            );
                                        }
                                    }}
                                    title="Send this customer a WhatsApp invite (delivers the approved template to their number)"
                                    className="inline-flex items-center gap-0.5 text-[10px] font-semibold rounded px-1.5 py-0.5 cursor-pointer hover:brightness-95"
                                    style={{
                                        backgroundColor: "#25D366",
                                        border: "1px solid #1da851",
                                        color: "#fff",
                                    }}
                                >
                                    <ChannelBadge channel="whatsapp" /> Invite to WhatsApp
                                </button>
                            );
                        }
                        return null;
                    })()}
                    {profile.merged_ids.length > 0 && (
                        <span className="text-[10px] text-violet-600 font-medium">
                            +{profile.merged_ids.length} merged
                        </span>
                    )}
                </div>

                {/* Reach-out actions — Call + Send template (to re-open a chat).
                    WhatsApp chats call on WhatsApp; a Messenger chat calls on
                    Messenger while the server says Messenger calling is on
                    (GET /calls/channels), else — and on Instagram, which has no
                    calling API — the Call button opens a sheet that offers a
                    WhatsApp call instead. The call card itself handles every
                    outcome, including "hasn't allowed calls yet" (it offers Send
                    call request — never sent for them). */}
                {(() => {
                    const valid = (d: string) => d.length >= 7 && d.length <= 15;
                    const digits = (profile.phone || "").replace(/\D/g, "");
                    const waIdentity = (profile.channels || []).find((c) => c.channel === "whatsapp")?.identifier || "";
                    const waDigits = (conversation.channel === "whatsapp"
                        ? conversation.wa_id || conversation.external_id || ""
                        : waIdentity).replace(/\D/g, "");
                    const callDigits = valid(waDigits) ? waDigits : valid(digits) ? digits : "";
                    // A Messenger chat: their PSID, and whether Messenger can call now.
                    const onMessenger = conversation.channel === "messenger" || (conversation.channel as string) === "facebook";
                    const psid = onMessenger ? String(conversation.external_id || "").replace(/\D/g, "") : "";
                    const messengerCall = !!psid && !!callCtx?.channels?.messenger?.outbound;
                    const meta = messengerCall ? undefined : META_CALL_SHEET[conversation.channel as string];
                    if (!callDigits && !meta && !messengerCall) return null;
                    // One call at a time: while one rings, is placed, live or ending,
                    // this button can't start another — and says why.
                    const busy = !!callCtx?.busy;
                    const withThem = busy && ((!!callDigits && callCtx?.waId === callDigits) || (!!psid && callCtx?.waId === psid));
                    const busyLabel = withThem ? "On a call" : "On another call";
                    const startMessengerCall = async () => {
                        if (!callCtx) return onToast("Calling unavailable", "error");
                        const convId = !String(conversation.id).startsWith("call:") ? conversation.id : null;
                        const r = await callCtx.initiateCall(psid, profile.name, convId, { channel: "messenger" });
                        if (!r.ok) onToast(r.error || "Couldn't place the call", "error");
                    };
                    const startCall = async () => {
                        if (!callCtx) return onToast("Calling unavailable", "error");
                        // A real WhatsApp thread id lets the card's "Open chat" go straight back here.
                        const convId = conversation.channel === "whatsapp" && !String(conversation.id).startsWith("call:")
                            ? conversation.id : null;
                        const r = await callCtx.initiateCall(callDigits, profile.name, convId);
                        if (!r.ok) onToast(r.error || "Couldn't place the call", "error");
                    };
                    return (
                        <>
                        <div className="flex gap-2 mt-3">
                            <button
                                type="button"
                                disabled={busy}
                                onClick={() => (messengerCall ? startMessengerCall() : meta ? setCallSheetOpen((v) => !v) : startCall())}
                                aria-expanded={meta ? callSheetOpen : undefined}
                                title={busy ? (withThem ? "You're on a call with this customer" : "End the current call first")
                                    : messengerCall ? "Call this customer on Messenger"
                                    : meta ? (meta.label === "Messenger" ? "Messenger calling isn't switched on — call on WhatsApp instead"
                                        : `${meta.label} can't take calls — call on WhatsApp instead`)
                                    : "Call this customer on WhatsApp"}
                                data-call-channel={messengerCall ? "messenger" : meta ? "sheet" : "whatsapp"}
                                className="flex-1 inline-flex items-center justify-center gap-1.5 h-11 rounded-lg text-xs font-semibold text-white transition-transform hover:brightness-95 active:scale-95 disabled:opacity-60"
                                style={{ background: messengerCall ? "#0066D6" : meta ? meta.ink : "#008069" }}
                            >
                                <svg width={15} height={15} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
                                    <path d="M3 5a2 2 0 012-2h3.28a1 1 0 01.948.684l1.498 4.493a1 1 0 01-.502 1.21l-2.257 1.13a11.042 11.042 0 005.516 5.516l1.13-2.257a1 1 0 011.21-.502l4.493 1.498a1 1 0 01.684.949V19a2 2 0 01-2 2h-1C9.716 21 3 14.284 3 6V5z" />
                                </svg>
                                {busy ? busyLabel : "Call"}
                            </button>
                            {valid(digits) && (
                            <button
                                type="button"
                                disabled={templateBusy}
                                onClick={async () => {
                                    setTemplateBusy(true);
                                    try {
                                        await whatsappApi.invite(profile.phone || digits, profile.name || "");
                                        onToast("Template sent ✓");
                                    } catch (e) {
                                        // The server says why — the chat is still open (just
                                        // reply), or this customer needs the follow-up template.
                                        onToast(apiErrorDetail(e) || "Couldn't send the template", "error");
                                    } finally { setTemplateBusy(false); }
                                }}
                                title="Send the approved WhatsApp template (re-opens the chat)"
                                className="flex-1 inline-flex items-center justify-center gap-1.5 h-11 rounded-lg text-xs font-semibold transition-transform hover:brightness-95 active:scale-95 disabled:opacity-60"
                                style={{ backgroundColor: "#eef2e8", color: "#3d5a30", border: "1px solid #cee6b2" }}
                            >
                                <svg width={15} height={15} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
                                    <path d="M4 4h16v12H5.17L4 17.17V4z" />
                                </svg>
                                {templateBusy ? "Sending…" : "Send template"}
                            </button>
                            )}
                        </div>
                        {meta && callSheetOpen && (
                            <MetaCallSheet
                                meta={meta}
                                first={(profile.name || "").trim().split(/\s+/)[0] || "them"}
                                name={profile.name}
                                callDigits={callDigits}
                                busy={busy}
                                busyLabel={busyLabel}
                                onCall={() => { setCallSheetOpen(false); startCall(); }}
                                onAsk={onPrefillReply ? (text) => { setCallSheetOpen(false); onPrefillReply(text); } : undefined}
                                onInvited={(phone) => { setCallSheetOpen(false); if (!valid(digits)) patch({ phone }); }}
                                onToast={onToast}
                                onClose={() => setCallSheetOpen(false)}
                            />
                        )}
                        {messengerCall ? (
                            <SidebarCallPermission key={`perm-m-${psid}`} waId={psid} channel="messenger"
                                first={firstName({ name: profile.name, from: psid, channel: "messenger" })} />
                        ) : callDigits && (
                            <SidebarCallPermission key={`perm-${callDigits}`} waId={callDigits}
                                first={firstName({ name: profile.name, from: callDigits })} />
                        )}
                        {(callDigits || psid) && <SidebarCalls key={`${callDigits}|${psid}`} waId={callDigits || undefined} psid={psid || undefined} />}
                        </>
                    );
                })()}
            </div>

            {/* Quick stats */}
            <div
                data-profile-quick-stats
                className={showOrders ? "grid grid-cols-3" : "grid"}
                style={{ borderBottom: "1px solid #e2e8f0" }}
            >
                {[
                    ...(showOrders ? [{
                        label: "Orders",
                        value: profile.total_orders || customerOrders.length,
                    },
                    {
                        label: "Collected",
                        value: collectedAmounts.length ? collectedAmounts.map(label => <div key={label}>{label}</div>) : "—",
                    }] : []),
                    {
                        label: "Convs",
                        value:
                            (profile.channels || []).reduce(
                                (s, c) => s + c.conversation_count,
                                0,
                            ) || 1,
                    },
                ].map((s) => (
                    <div
                        key={s.label}
                        className="px-3 py-2.5 text-center last:border-0"
                        style={{ borderRight: "1px solid #e2e8f0" }}
                    >
                        <div
                            className="text-[11px] font-bold"
                            style={{ color: "#16270c" }}
                        >
                            {s.value}
                        </div>
                        <div
                            className="text-[10px]"
                            style={{ color: "#334155" }}
                        >
                            {s.label}
                        </div>
                    </div>
                ))}
            </div>

            </ProfileTools>)}
            {!pinSummary && workspace?.contextIdentity && (activeTab === "insights" || (compactProfile && activeTab === "profile")) &&
                <div className="px-4">{leadScore}</div>}

            {workspace?.shortcut && !(pinSummary && workspace.shortcut.label === "Purchase history") &&
                <button type="button" data-customer-workspace-shortcut
                className="mx-3 mb-2 flex items-center justify-between gap-2 rounded-lg bg-[#e8eff1] px-3 py-2 text-start text-xs text-[#385967] dark:bg-slate-800 dark:text-sky-200"
                onClick={() => setActiveTab(workspace.shortcut!.tab)}>
                <span><strong>{workspace.shortcut.label}</strong>{workspace.shortcut.detail && " · " + workspace.shortcut.detail}</span>
                <span aria-hidden>›</span>
            </button>}
            {!workspace?.shortcut && workspace?.latest && <button type="button"
                className="shrink-0 flex items-center justify-between gap-2 px-4 py-2 border-b border-stone-200 dark:border-slate-700 text-start text-xs text-[#276754] dark:text-[#9bdfc8]"
                data-customer-workspace-latest
                onClick={() => setActiveTab("activity")}>
                <span><strong className="block">Latest activity</strong>{" "}{workspace.latest.label}</span>
                {workspace.latest.at && <span className="shrink-0">{timeAgo(workspace.latest.at)}</span>}
            </button>}
            {compactWorkspace && <div data-workspace-tabs-anchor aria-hidden/>}
            <div className="flex shrink-0" role="group" aria-label="Customer workspace views"
                style={compactWorkspace ? undefined : { borderBottom: "1px solid #e2e8f0" }}>
                {workspaceTabs.map((tab) => (
                    <button
                        key={tab}
                        type="button"
                        aria-pressed={activeTab === tab}
                        onClick={() => setActiveTab(tab)}
                        className={`flex-1 font-semibold transition-colors border-b-2 ${
                            workspace ? "min-h-11 px-1 text-xs capitalize" : "py-2 text-[10px] uppercase tracking-wider"
                        } ${activeTab === tab
                            ? "border-[#276754] text-[#276754] dark:border-emerald-300 dark:text-emerald-300"
                            : "border-transparent text-slate-500 dark:text-slate-400"
                        }`}
                    >
                        {tab === "lead-score" ? "Lead score" : tab}
                    </button>
                ))}
            </div>

            {workspace && activeTab === "activity" && <div data-workspace-content>
                {showOrders && <div data-activity-shortcuts>
                    <button type="button" aria-expanded={commitmentOpen}
                        onClick={() => setCommitmentContact(commitmentOpen ? undefined : conversation.id)}>Commitment history</button>
                    <button type="button" onClick={() => setActiveTab("insights")}>Customer insights</button>
                    {commitmentOpen && <div><CommitmentHistory key={conversation.id} conversationId={conversation.id}/></div>}
                </div>}
                {workspace.activity}
            </div>}
            {/* Tab content */}
            <div data-workspace-content={contactWorkspace || compactWorkspace || notesTarget !== undefined || undefined} hidden={!!workspace && activeTab === "activity"}
                className="min-h-0 flex-1 overflow-y-auto px-4 py-4"
                style={contactWorkspace ? undefined : { backgroundColor: "#f8fafc" }}
            >
                {activeTab === "profile" && (
                    <>
                        {!hideNeemaTools && <>
                            <AskNeemaBox conversationId={conversation.id} />
                            <AnswerViaNeemaBox conversationId={conversation.id} />
                        </>}
                        <div data-contact-details data-workspace-contact-details={contactWorkspace || undefined}><Section title={contactWorkspace ? "Contact Details" : "Contact details"} key={who}>
                            {!contactWorkspace && profile.lead_source && (
                                <div
                                    style={{
                                        display: "flex",
                                        alignItems: "center",
                                        justifyContent: "space-between",
                                        padding: "6px 0",
                                        fontSize: 10,
                                    }}
                                >
                                    <span style={{ color: "var(--muted, #6b7280)" }}>
                                        Source
                                    </span>
                                    <span
                                        style={{
                                            display: "inline-flex",
                                            alignItems: "center",
                                            gap: 6,
                                            fontWeight: 500,
                                        }}
                                        title="Where this lead first found us"
                                    >
                                        <span>
                                            {(SOURCE_META[profile.lead_source] ??
                                                SOURCE_META.other).icon}
                                        </span>
                                        {(SOURCE_META[profile.lead_source] ??
                                            { label: profile.lead_source }).label}
                                    </span>
                                </div>
                            )}
                            {profile.ad_ref && (
                                <div className="flex items-start justify-between py-1.5 border-b border-stone-50"
                                     title="First-touch ad attribution captured from the webhook">
                                    <span className="text-[10px] text-stone-500 dark:text-slate-400 w-20 flex-shrink-0 pt-0.5">First ad</span>
                                    <span className="text-[10px] text-stone-700 dark:text-slate-300 text-right flex-1 break-words min-w-0">
                                        📣 {profile.ad_ref.headline
                                            || (profile.ad_ref.ad_id ? `Ad ${profile.ad_ref.ad_id}` : profile.ad_ref.source_type || "ad")}
                                    </span>
                                </div>
                            )}
                            {activeProduct && <ActiveProductEvidence focus={activeProduct} clearing={clearingProduct}
                                onClear={canCorrectActiveProduct ? clearActiveProduct : undefined} />}
                            <EditableField
                                label="Name"
                                maxLength={100}
                                required
                                disabled={saving || !ready}
                                value={profile.name || ""}
                                onChange={(v) => patch({ name: v })}
                                placeholder="Full name"
                            />
                            {!contactWorkspace && (namedProfiles.size > 1 || [...namedProfiles.keys()].some(name => name !== profile.name)) &&
                                <div className="border-b border-slate-100 py-2 dark:border-slate-700">
                                    <h4 className="mb-1 text-xs font-medium text-slate-600 dark:text-slate-300">Names on file</h4>
                                    <dl className="space-y-1 text-xs">
                                        {[...namedProfiles].map(([name, sources]) => <div key={name} className="flex flex-wrap justify-between gap-x-3 break-words">
                                            <dt className="font-medium [overflow-wrap:anywhere]">{name}</dt>
                                            <dd className="text-slate-600 dark:text-slate-300">{[...sources].join(" · ")}</dd>
                                        </div>)}
                                    </dl>
                                </div>}
                            <EditableField
                                label="Role"
                                maxLength={100}
                                disabled={saving || !ready}
                                value={profile.role || ""}
                                onChange={(v) => patch({ role: v })}
                                placeholder="Bishop / Pastor / Founder…"
                            />
                            <EditableField
                                label="Ministry"
                                maxLength={200}
                                disabled={saving || !ready}
                                value={profile.organization || ""}
                                onChange={(v) => patch({ organization: v })}
                                placeholder="Church / ministry / organization"
                            />
                            <EditableField
                                label="Email"
                                maxLength={200}
                                disabled={saving || !ready}
                                value={profile.email || ""}
                                reportedValue={profile.reported_contact?.email}
                                onChange={(v) => patch({ email: v })}
                                placeholder="email@example.com"
                                type="email"
                            />
                            <EditableField
                                label="Phone"
                                phoneStatus={profile.phone && !profile.phone_verified &&
                                    profile.captured_phones?.some(p => p.number === profile.phone && !p.verified && !p.assumed && p.source?.endsWith("_capture"))
                                    ? "Shared in chat · Unverified" : undefined}
                                type="tel"
                                maxLength={30}
                                disabled={saving || !ready}
                                value={profile.phone || ""}
                                reportedValue={formatPhone(profile.reported_contact?.phone ??
                                    (!profile.phone ? conversation.reported_phone : undefined))}
                                onChange={(v) => patch({ phone: v })}
                                placeholder="Add phone number"
                            />
                            {profile.purchase_links?.map(link => (
                                <div key={link.merge_id || link.order} className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-amber-50 px-2 py-2 text-xs text-amber-900 dark:bg-amber-950 dark:text-amber-200">
                                    <div>
                                        <p className="font-semibold">{link.status === "linked" ? "Linked via purchase" : link.status === "review" ? "Purchase link needs review" : "Purchase confirmed · Awaiting WhatsApp"}</p>
                                        <p className="break-all">{link.order}{link.phone !== profile.phone && ` · ${formatPhone(link.phone)}`}</p>
                                    </div>
                                    {profile.can_undo_purchase_link && link.merge_id && link.status === "linked" && <button type="button"
                                        className="rounded border border-amber-300 px-2 py-1 font-semibold"
                                        onClick={async () => {
                                            try {
                                                await crmReq("POST", `/admin/customers/${encodeURIComponent(custId)}/unmerge${chParam}`, { merge_id: link.merge_id });
                                                onToast("Purchase link undone");
                                                loadProfile();
                                            } catch {
                                                onToast("Failed to undo purchase link", "error");
                                            }
                                        }}>Undo link</button>}
                                </div>
                            ))}
                            <EditableField
                                label="Country"
                                maxLength={100}
                                required
                                disabled={saving || !ready}
                                value={profile.country || ""}
                                onChange={(v) => patch({ country: v })}
                                placeholder="Country or territory"
                            />
                            {!contactWorkspace && profile.geo?.discrepancy && profile.geo.telephone_country?.value && (
                                <div
                                    className="flex items-start justify-between py-1.5 border-b border-stone-50"
                                    title={geoTitle(profile.geo.telephone_country)}
                                >
                                    <span className="text-[10px] text-stone-400 w-20 flex-shrink-0 pt-0.5">Number from</span>
                                    <span className="text-[10px] text-stone-700 text-right flex-1">
                                        {countryFullName(
                                            profile.geo.telephone_country.value,
                                            profile.geo.telephone_country.label,
                                        )}
                                        {profile.geo.telephone_country.detail ? ` (${profile.geo.telephone_country.detail})` : ""}
                                    </span>
                                </div>
                            )}
                            {/* Verify / correct (slice 17): a placement nobody has confirmed can be
                                confirmed in one click (recorded as the operator's confirmation);
                                correcting it is typing the country above. Earlier readings on hover. */}
                            {!contactWorkspace && profile.geo?.decision?.country_iso && profile.geo.decision.confidence !== "confirmed" && (
                                <div className="flex items-start justify-between py-1.5 border-b border-stone-50">
                                    <span className="text-[10px] text-stone-400 w-20 flex-shrink-0 pt-0.5">Placement</span>
                                    <span className="text-[10px] text-right flex-1 flex items-center justify-end gap-2">
                                        <span
                                            className="text-stone-500"
                                            title={[
                                                geoTitle(profile.geo.decision),
                                                ...((profile.geo.history ?? []) as { attr?: string; value?: string; by?: string; at?: string }[])
                                                    .slice(-5)
                                                    .map((h) => `earlier: ${h.attr ?? ""} ${h.value ?? ""} (${h.by ?? "?"}${h.at ? `, ${fmtDate(h.at)}` : ""})`),
                                            ].filter(Boolean).join("\n")}
                                        >
                                            {profile.geo.decision.confidence_label ?? "Unconfirmed"}
                                            {(profile.geo.history?.length ?? 0) > 0 ? ` · ${profile.geo.history!.length} earlier` : ""}
                                        </span>
                                        <button
                                            type="button"
                                            disabled={saving}
                                            onClick={() => {
                                                const iso = profile.geo?.decision?.country_iso;
                                                if (!iso) return;
                                                void patch({ country_iso: iso });
                                            }}
                                            className="text-[10px] font-semibold px-1.5 py-0.5 rounded border border-emerald-300 text-emerald-700 bg-emerald-50 hover:bg-emerald-100 disabled:opacity-50"
                                            title={`Confirm ${countryFullName(profile.geo.decision.country_iso, profile.geo.decision.country)} as where this customer is (recorded as your confirmation)`}
                                        >
                                            Confirm
                                        </button>
                                    </span>
                                </div>
                            )}
                            {!contactWorkspace && <EditableField
                                label="Location"
                                maxLength={200}
                                disabled={saving || !ready}
                                value={profile.location || ""}
                                onChange={(v) => patch({ location: v })}
                                placeholder="Area or neighbourhood"
                            />}
                            {EDITABLE_CONTACT_DETAILS.map(field => <EditableField
                                key={field.key} label={field.label} maxLength={field.maxLength}
                                disabled={saving || !ready}
                                value={profile.contact_details?.[field.key] || (contactWorkspace && field.key === "delivery_location"
                                    ? [profile.contact_details?.address_line1, profile.contact_details?.address_line2,
                                        profile.contact_details?.region, profile.contact_details?.postal_code].filter(Boolean).join(", ")
                                    : "")}
                                onChange={value => patch({ [field.key]: value })}
                                placeholder={field.placeholder}
                            />)}
                            {!contactWorkspace && capturedDetails.length > 0 && <dl className="text-xs">
                                {capturedDetails.map(({ label, value }) => <div key={label}
                                    className="grid grid-cols-[minmax(80px,1fr)_minmax(0,2fr)] gap-3 border-b border-slate-100 py-2 leading-5 dark:border-slate-700">
                                    <dt className="font-medium text-slate-600 dark:text-slate-300">{label}</dt>
                                    <dd className="break-words text-[#16270c] dark:text-slate-100">{value}</dd>
                                </div>)}
                            </dl>}
                            {!contactWorkspace && !!additionalPhones.length && <div className="border-t border-slate-100 py-2 text-xs dark:border-slate-700">
                                <h4 className="font-medium text-slate-600 dark:text-slate-300">Other numbers on file</h4>
                                {additionalPhones.map(({ number, verified, assumed, source }) => <div key={number} className="mt-1 flex flex-wrap justify-between gap-x-2">
                                    <bdi dir="ltr" className="tabular-nums">{formatPhone(number)}</bdi>
                                    <span className="text-slate-600 dark:text-slate-300">
                                        {capturedPhoneSource(source)} · {verified ? "Verified" : assumed ? "Country code unconfirmed" : "Unverified"}
                                    </span>
                                </div>)}
                            </div>}
                            {((!compactWorkspace && showSenderId) || channelProfiles.length > 0) &&
                                <details className="mt-2 text-xs text-slate-600 dark:text-slate-300">
                                    <summary className="cursor-pointer py-1">Channel profile</summary>
                                    {!compactWorkspace && showSenderId && <div className="mt-1">Sender ID <bdi dir="ltr" className="select-all [overflow-wrap:anywhere]">{senderId}</bdi></div>}
                                    {channelProfiles.map(identity => {
                                        const { username, locale, account_id } = identity.profile ?? {};
                                        return <div key={`${identity.channel}:${identity.external_id}`} className="mt-1 [overflow-wrap:anywhere]">
                                            {CH_META[identity.channel]?.label || identity.channel}
                                            {username && ` · @${username.replace(/^@/, "")}`}
                                            {locale && ` · Locale ${locale}`}
                                            {account_id && account_id !== senderId && <div>Account ID <bdi dir="ltr" className="select-all">{account_id}</bdi></div>}
                                        </div>;
                                    })}
                                </details>}
                            {!contactWorkspace && profile.parish?.name && (
                                <div className="flex items-start justify-between py-1.5 border-b border-stone-50">
                                    <span className="text-[10px] text-stone-400 w-20 flex-shrink-0 pt-0.5">Parish</span>
                                    <span className="text-[10px] text-stone-700 text-right flex-1">
                                        ⛪ {profile.parish.name}
                                        {profile.parish.location ? ` · ${profile.parish.location}` : ""}
                                    </span>
                                </div>
                            )}
                        </Section>

                        </div>
                        {!profile.hub_contact && profile.hub_contact_status && profile.hub_contact_status !== "available" &&
                            <Section title="Hub contact record" cardIcon={<ReceiptText size={15} aria-hidden/>}>
                                <p className="text-xs leading-5 text-slate-600 dark:text-slate-300">
                                    {hubContactMessages[profile.hub_contact_status]}
                                </p>
                            </Section>}
                        {profile.hub_contact && <Section title="Hub contact record" cardIcon={<ReceiptText size={15} aria-hidden/>}>
                            <InsightRows rows={[
                                {label: "Customer", value: [profile.hub_contact.first_name, profile.hub_contact.last_name].filter(Boolean).join(" ")},
                                {label: "Customer number", value: profile.hub_contact.customer_number},
                                {label: "Phone", value: profile.hub_contact.phone && formatPhone(profile.hub_contact.phone)},
                                {label: "Email", value: profile.hub_contact.email},
                                {label: "Company", value: profile.hub_contact.company},
                            ].filter(row => !!row.value).map(row => ({label: row.label, value: row.value ?? ""}))}/>
                            {profile.hub_contact.addresses.map((address, index) => {
                                const kind = address.address_type === "both" ? "Shipping and billing"
                                    : address.address_type === "shipping" ? "Shipping" : "Billing";
                                const locality = [address.city, address.state_province, address.postal_code].filter(Boolean).join(", ");
                                return <address key={index}
                                    className="mt-2 rounded-lg bg-slate-50 px-3 py-2 text-[11px] not-italic leading-4 text-slate-700 dark:bg-slate-800 dark:text-slate-200">
                                    <div className="font-semibold">{kind}{address.is_default ? " · Default" : ""}</div>
                                    {[address.label, address.address_line1, address.address_line2, locality,
                                        address.country_code && countryFullName(address.country_code)]
                                        .filter(Boolean).map((line, i) => <div key={i} className="break-words">{line}</div>)}
                                </address>;
                            })}
                        </Section>}

                        {!contactWorkspace && leadPipeline}

                        <Section title="Tags">
                            {!ready ? (
                                <p className="text-[10px] italic" style={{ color: "#94a3b8" }} data-profile-wait>
                                    {detail === "failed" ? "Not loaded. Retry above to see and edit." : "Loading…"}
                                </p>
                            ) : (<>
                            <div className="flex flex-wrap gap-1 mb-2">
                                {(profile.tags || []).map((tag) => (
                                    <span
                                        key={tag}
                                        className="inline-flex items-center gap-1 text-[10px] rounded px-1.5 py-0.5"
                                        style={{
                                            backgroundColor: "#f1f5f9",
                                            color: "#1e293b",
                                        }}
                                    >
                                        {tag}
                                        <button
                                            onClick={() => removeTag(tag)}
                                            className="text-stone-400 hover:text-red-500 ml-0.5"
                                        >
                                            ×
                                        </button>
                                    </span>
                                ))}
                            </div>
                            <div className="flex gap-1">
                                <input
                                    value={tagInput}
                                    onChange={(e) =>
                                        setTagInput(e.target.value)
                                    }
                                    onKeyDown={(e) =>
                                        e.key === "Enter" && addTag()
                                    }
                                    placeholder="Add tag…"
                                    className="flex-1 text-xs rounded px-2 py-1 focus:outline-none"
                                    style={{
                                        backgroundColor: "white",
                                        border: "1px solid #b5da8b",
                                        color: "#16270c",
                                    }}
                                />
                                <button
                                    onClick={addTag}
                                    className="text-xs font-semibold px-2 py-1 rounded transition-colors"
                                    style={{
                                        backgroundColor: "#f8fafc",
                                        color: "#1e293b",
                                        border: "1px solid #b5da8b",
                                    }}
                                >
                                    +
                                </button>
                            </div>
                            </>)}
                        </Section>

                        {renderNotes("profile")}

                        <Section
                            title="Cross-channel Identity"
                            action={
                                <button
                                    onClick={() => setShowMerge(!showMerge)}
                                    className="flex items-center gap-1 text-[10px] font-semibold px-2 py-1 rounded-lg transition-colors"
                                    style={
                                        showMerge
                                            ? {
                                                  backgroundColor: "#e2e8f0",
                                                  color: "#1e293b",
                                                  border: "1px solid #cbd5e1",
                                              }
                                            : {
                                                  backgroundColor: "#f8fafc",
                                                  color: "#1e293b",
                                                  border: "1px solid #b5da8b",
                                              }
                                    }
                                >
                                    <svg
                                        className="w-2.5 h-2.5"
                                        fill="none"
                                        stroke="currentColor"
                                        viewBox="0 0 24 24"
                                    >
                                        <path
                                            strokeLinecap="round"
                                            strokeLinejoin="round"
                                            strokeWidth={2.5}
                                            d={
                                                showMerge
                                                    ? "M6 18L18 6M6 6l12 12"
                                                    : "M12 4v16m8-8H4"
                                            }
                                        />
                                    </svg>
                                    {showMerge ? "Cancel" : "Review duplicates"}
                                </button>
                            }
                        >
                            <p className="mb-2 text-[11px] text-slate-600 dark:text-slate-300">
                                Profiles link after a Hub-confirmed purchase under the customer’s shared WhatsApp number or a verified WhatsApp handoff.
                            </p>
                            {(profile.channels || []).filter(channel => !profile.linked_identities?.some(
                                identity => identity.channel === channel.channel && identity.external_id === channel.identifier
                            )).map((ch) => (
                                <div
                                    key={ch.channel + ch.identifier}
                                    className="flex items-center gap-2 py-1.5 border-b border-stone-50 last:border-0"
                                >
                                    <ChannelBadge channel={ch.channel} />
                                    <div className="flex-1 min-w-0">
                                        <div data-contact-channel-label
                                            className="text-[10px] font-semibold text-stone-700 capitalize">
                                            {ch.channel}
                                        </div>
                                        <div className="text-[10px] text-stone-400 truncate font-mono">
                                            {formatPhone(ch.identifier)}
                                        </div>
                                    </div>
                                    <div className="text-[10px] text-stone-400 text-right flex-shrink-0">
                                        <div>{ch.conversation_count} conv</div>
                                        <div>{timeAgo(ch.last_seen)}</div>
                                    </div>
                                </div>
                            ))}
                            {/* Linked identities — the real cross-channel spine */}
                            {(profile.linked_identities?.length ?? 0) > 0 && (
                                <div className="mt-2 space-y-1">
                                    {profile.linked_identities!.map((id) => {
                                        const meta = CH_META[id.channel] ?? { label: id.channel, color: "#64748b" };
                                        // A real WhatsApp number (not a phantom Meta id) opens a
                                        // wa.me chat; every other channel jumps to that
                                        // conversation inside Neema. Both are one tap.
                                        const digits = (id.external_id || "").replace(/\D/g, "");
                                        const isRealPhone = id.channel === "whatsapp" && /^\+?[1-9]\d{6,14}$/.test(id.external_id);
                                        const clickable = isRealPhone || !!onOpenIdentity;
                                        const onClick = () => {
                                            if (onOpenIdentity) onOpenIdentity(id.channel, id.external_id);
                                            else if (isRealPhone) window.open(`https://wa.me/${digits}`, "_blank", "noopener");
                                        };
                                        return (
                                            <button
                                                key={id.channel + id.external_id}
                                                type="button"
                                                onClick={clickable ? onClick : undefined}
                                                disabled={!clickable}
                                                title={isRealPhone ? "Open WhatsApp chat" : `Open ${meta.label} conversation`}
                                                className={`w-full flex items-center gap-2 p-2 rounded-lg text-left transition-colors ${clickable ? "hover:brightness-95 cursor-pointer" : "cursor-default"}`}
                                                style={{ backgroundColor: "#f8fafc", border: "1px solid #e2e8f0" }}
                                            >
                                                <span className="w-2 h-2 rounded-full flex-shrink-0" style={{ backgroundColor: meta.color }} />
                                                <div className="min-w-0 flex-1">
                                                    <div className="text-[10px] font-semibold" style={{ color: meta.color }}>{meta.label}</div>
                                                    <div className="text-[10px] font-mono truncate" style={{ color: "#64748b" }}>
                                                        {isRealPhone ? formatPhone(id.external_id) : id.external_id}
                                                    </div>
                                                </div>
                                                {clickable && (
                                                    <span className="text-[10px] flex-shrink-0" style={{ color: meta.color }} aria-hidden>↗</span>
                                                )}
                                                {id.confidence && (
                                                    <span className="text-[10px] px-1.5 py-0.5 rounded-full flex-shrink-0" style={{ backgroundColor: "#f1f5f9", color: "#64748b" }}>
                                                        {id.confidence}
                                                    </span>
                                                )}
                                            </button>
                                        );
                                    })}
                                </div>
                            )}
                            {!!additionalPhones.length && (
                                <div className="mt-3 border-t border-slate-100 pt-2 dark:border-slate-700">
                                    <h4 className="text-[10px] font-semibold text-slate-600 dark:text-slate-300">Captured numbers</h4>
                                    {additionalPhones.map(phone => <div key={phone.number}
                                        className="mt-1 flex flex-wrap justify-between gap-x-2 text-[11px]">
                                        <span className="tabular-nums">{formatPhone(phone.number)}</span>
                                        <span className="text-slate-500 dark:text-slate-400">
                                            {capturedPhoneSource(phone.source)} · {phone.verified ? "Verified" : "Unverified"}
                                        </span>
                                    </div>)}
                                </div>
                            )}
                            {profile.merged_ids.length > 0 && (
                                <div className="mt-2 p-2 rounded-lg" style={{ backgroundColor: "#f1f5f9", border: "1px solid #e2e8f0" }}>
                                    <div className="text-[10px] font-semibold mb-1" style={{ color: "#1e293b" }}>
                                        Merged ({profile.merged_ids.length})
                                    </div>
                                    {profile.merged_ids.map((mid) => (
                                        <div key={mid} className="flex items-center justify-between gap-2 py-0.5">
                                            <span className="text-[10px] font-mono" style={{ color: "#0f172a" }}>{formatPhone(mid)}</span>
                                            <button
                                                onClick={async () => {
                                                    try {
                                                        await crmReq("POST", `/admin/customers/${encodeURIComponent(profile.wa_id || custId)}/unmerge${chParam}`, { merge_with: mid });
                                                        onToast("Unmerged");
                                                        loadProfile();
                                                    } catch {
                                                        onToast("Failed to unmerge", "error");
                                                    }
                                                }}
                                                className="text-[10px] font-semibold px-1.5 py-0.5 rounded hover:opacity-80 flex-shrink-0"
                                                style={{ color: "#1e293b", border: "1px solid #cbd5e1" }}
                                            >
                                                Unmerge
                                            </button>
                                        </div>
                                    ))}
                                </div>
                            )}
                            {showMerge && (
                                <div
                                    className="mt-3 rounded-xl border-2 border-dashed overflow-hidden"
                                    style={{
                                        borderColor: "#cbd5e1",
                                        backgroundColor: "#f8fafc",
                                    }}
                                >
                                    <div className="px-3 pt-3 pb-2">
                                        <div className="flex items-center gap-2 mb-2">
                                            <div
                                                className="w-7 h-7 rounded-lg flex items-center justify-center text-sm flex-shrink-0"
                                                style={{
                                                    backgroundColor: "#e2e8f0",
                                                    color: "#1e293b",
                                                }}
                                            >
                                                ⊕
                                            </div>
                                            <div>
                                                <div
                                                    className="text-xs font-bold"
                                                    style={{ color: "#1e293b" }}
                                                >
                                                    Merge Profiles
                                                </div>
                                                <div
                                                    className="text-[10px]"
                                                    style={{ color: "#334155" }}
                                                >
                                                    Combine duplicate customer
                                                    records
                                                </div>
                                            </div>
                                        </div>
                                        {/* Evidence-backed candidates — one click, no typing. */}
                                        {mergeSugs === null ? (
                                            <p className="text-[10px] mb-2 italic" style={{ color: "#64748b" }}>
                                                Scanning for likely duplicates…
                                            </p>
                                        ) : mergeSugs.length > 0 ? (
                                            <div className="mb-2.5 flex flex-col gap-1.5">
                                                {mergeSugs.map((s) => (
                                                    <div key={s.merge_with}
                                                         className="flex items-center gap-2 rounded-lg px-2.5 py-2 bg-white"
                                                         style={{ border: s.strength === "strong"
                                                             ? "1.5px solid #86c95e" : "1px solid #e2e8f0" }}>
                                                        <div className="flex-1 min-w-0">
                                                            <div className="text-[10px] font-semibold text-[#16270c] truncate">
                                                                {s.name || s.phone || s.merge_with}
                                                                {s.country ? <span className="font-normal text-[#64748b]"> · {s.country}</span> : null}
                                                            </div>
                                                            <div className="flex flex-wrap gap-1 mt-0.5">
                                                                {s.evidence.map((ev) => (
                                                                    <span key={ev}
                                                                          className="text-[10px] px-1.5 py-0.5 rounded-full"
                                                                          style={{ backgroundColor: s.strength === "strong" ? "#e9f6df" : "#f1f5f9",
                                                                                   color: s.strength === "strong" ? "#427425" : "#475569" }}>
                                                                        {ev}
                                                                    </span>
                                                                ))}
                                                            </div>
                                                        </div>
                                                        <button
                                                            onClick={() => doMerge(s.merge_with)}
                                                            className="text-[10px] font-bold px-2.5 py-1.5 rounded-lg text-white flex-shrink-0"
                                                            style={{ backgroundColor: "#1e293b" }}>
                                                            Merge
                                                        </button>
                                                    </div>
                                                ))}
                                            </div>
                                        ) : (
                                            <p className="text-[10px] mb-2 italic" style={{ color: "#64748b" }}>
                                                No likely duplicates found — you can still merge manually below.
                                            </p>
                                        )}
                                        <p
                                            className="text-[10px] mb-2.5 leading-relaxed"
                                            style={{ color: "#1e293b" }}
                                        >
                                            Enter the phone / wa_id of the
                                            profile to merge{" "}
                                            <em>into this one</em>. Their orders
                                            and channels will be combined here.
                                        </p>
                                        <input
                                            value={mergeQuery}
                                            onChange={(e) =>
                                                setMergeQuery(e.target.value)
                                            }
                                            placeholder="e.g. 254700123456"
                                            className="w-full text-xs rounded-lg px-2.5 py-2 mb-2.5 focus:outline-none focus:ring-2"
                                            style={{
                                                backgroundColor: "white",
                                                border: "1.5px solid #cbd5e1",
                                                color: "#16270c",
                                                fontSize: 10,
                                            }}
                                            onFocus={(e) => {
                                                (
                                                    e.target as HTMLInputElement
                                                ).style.borderColor = "#1e293b";
                                            }}
                                            onBlur={(e) => {
                                                (
                                                    e.target as HTMLInputElement
                                                ).style.borderColor = "#cbd5e1";
                                            }}
                                        />
                                        <div className="flex gap-1.5">
                                            <button
                                                onClick={() => doMerge(mergeQuery)}
                                                className="flex-1 text-[10px] font-bold py-1.5 rounded-lg text-white transition-colors"
                                                style={{
                                                    backgroundColor: "#1e293b",
                                                }}
                                            >
                                                ⊕ Merge now
                                            </button>
                                            <button
                                                onClick={() => {
                                                    setShowMerge(false);
                                                    setMergeQuery("");
                                                }}
                                                className="text-[10px] font-semibold px-3 py-1.5 rounded-lg border transition-colors"
                                                style={{
                                                    borderColor: "#cbd5e1",
                                                    color: "#1e293b",
                                                    backgroundColor: "white",
                                                }}
                                            >
                                                Cancel
                                            </button>
                                        </div>
                                    </div>
                                </div>
                            )}
                        </Section>
                    </>
                )}

                {contactWorkspace && activeTab === "lead-score" && <>
                    <Section title="Lead score" cardIcon={<Gauge size={15} aria-hidden/>}>
                        {!pinSummary ? leadScore : <p className="text-xs text-slate-600 dark:text-slate-300">
                            {detail === "ready" ? <><strong className={scoreColor}>{computedScore}/100</strong>
                                {" · "}{stageLabel(profile.lead_stage)}</> : "Score unavailable"}
                        </p>}
                    </Section>
                    {leadPipeline}
                </>}
                {activeTab === "insights" && (
                    <div data-client-insights={contactWorkspace || undefined}>
                        {workspace?.hold && <Section title="Right now">
                            <div className="rounded-xl bg-amber-50 p-3 text-xs text-amber-900 dark:bg-amber-950 dark:text-amber-200">
                                <p className="font-semibold">Waiting · {workspace.hold.reason}</p>
                                <p className="mt-1">{workspace.hold.check_in_at ? "Next check-in" : "Pause until"} · {
                                    new Date(workspace.hold.check_in_at || workspace.hold.until).toLocaleString()
                                }</p>
                            </div>
                        </Section>}
                        {canSeeOrders && workspace?.quote && <Section title="Latest verified quote">
                            <div className="rounded-xl border border-stone-200 p-3 text-xs dark:border-slate-700">
                                {workspace.quote.lines.map((line, i) => <div key={i} className="flex justify-between gap-3 py-1">
                                    <span>{line.name}</span>
                                    <span className="shrink-0 font-semibold">{line.currency} {line.price}</span>
                                </div>)}
                                {workspace.openQuote && <button type="button" className="mt-2 min-h-8 font-semibold text-emerald-800 underline dark:text-emerald-300"
                                    onClick={workspace.openQuote}>View quoted message</button>}
                            </div>
                        </Section>}

                        {showOrders && !contactWorkspace && <CommitmentHistory key={conversation.id} conversationId={conversation.id}/>}
                        {showOrders && profile.snapshot && (
                            <Section title="Right now" cardIcon={<Target size={15} aria-hidden/>}>
                                {/* The commercial snapshot — every line a recorded fact
                                    (the deal, the customer-state floor, the orders with
                                    their payment status, the open commitment), and ONE
                                    next best action with its reason. No model behind it. */}
                                {profile.snapshot.next_best_action && (
                                    <div className={`mb-3 rounded-lg border-l-2 px-3 py-2.5
                                        ${profile.snapshot.next_best_action.kind === "none"
                                            ? "border-[#e4ebe6] bg-[#f3f6f4] dark:border-[#314359] dark:bg-[#1d2c41]"
                                            : "border-[#f59e0c] bg-[#fff5e7] dark:border-[#ffbf60] dark:bg-[#362a22]"}`}>
                                        <p className="text-xs font-bold leading-relaxed text-[#18332b] dark:text-[#f3faf6]">
                                            {profile.snapshot.next_best_action.action}
                                        </p>
                                        <p className="mt-0.5 text-[10px] leading-relaxed text-[#536b63] dark:text-[#b2c7c2]">
                                            {profile.snapshot.next_best_action.reason}
                                        </p>
                                    </div>
                                )}
                                <InsightRows rows={[
                                        profile.snapshot.customer_state?.label && {
                                            label: "They said",
                                            value: profile.snapshot.customer_state.label,
                                            title: profile.snapshot.customer_state.at
                                                ? `${timeAgo(profile.snapshot.customer_state.at)} · read by the ${profile.snapshot.customer_state.source ?? "floor"}`
                                                : undefined,
                                        },
                                        profile.snapshot.hold?.until && {
                                            label: "On hold until",
                                            value: fmtDate(profile.snapshot.hold.until),
                                            title: "No outreach until then; the scheduled check-in returns",
                                        },
                                        profile.snapshot.commitment?.item && {
                                            label: "Promised check",
                                            value: `${profile.snapshot.commitment.item}${profile.snapshot.commitment.overdue ? " · overdue" : ""}`,
                                            title: profile.snapshot.commitment.escalation
                                                ? `Escalated to the ${profile.snapshot.commitment.escalation}`
                                                : "Open with the team",
                                        },
                                        profile.snapshot.open_order && {
                                            label: "Unpaid order",
                                            value: `${profile.snapshot.open_order.number ? `#${profile.snapshot.open_order.number} · ` : ""}${moneyLabel(profile.snapshot.open_order.total, profile.snapshot.open_order.currency)}`,
                                            title: `Placed ${profile.snapshot.open_order.age_days ?? 0} day(s) ago · ${profile.snapshot.open_order.payment_status ?? "unpaid"}`,
                                        },
                                        profile.snapshot.interest && {
                                            label: "Interest",
                                            value: profile.snapshot.interest,
                                            title: profile.snapshot.deal_blocking ?? "From the deal record",
                                        },
                                        (profile.snapshot.cart_items ?? 0) > 0 && {
                                            label: "In the cart",
                                            value: `${profile.snapshot.cart_items} item(s)`,
                                            title: undefined,
                                        },
                                    ].filter((r): r is { label: string; value: string; title: string | undefined } => Boolean(r))}/>
                            </Section>
                        )}

                        {showOrders && <>
                        <Section title="Purchase summary" cardIcon={<ReceiptText size={15} aria-hidden/>}>
                            {profile.purchase_history?.status === "unavailable" && (
                                <div
                                    className="mb-2 rounded-md px-2 py-1.5 text-[10px]"
                                    style={{ backgroundColor: "#fff7ed", border: "1px solid #fed7aa", color: "#9a3412" }}
                                    title={profile.purchase_history.why || undefined}
                                >
                                    The shop&apos;s purchase history could not be read just now. The figures
                                    below are only orders placed through Neema — this is not a full history.
                                </div>
                            )}
                            {profile.purchase_history?.status === "none" && (
                                <div
                                    className="mb-2 rounded-md px-2 py-1.5 text-[10px]"
                                    style={{ backgroundColor: "#f1f5f9", border: "1px solid #e2e8f0", color: "#334155" }}
                                >
                                    No purchases on the shop&apos;s record under this customer&apos;s number.
                                </div>
                            )}
                            {!!profile.purchase_history?.unverified_numbers && (
                                <div className="mb-2 text-[10px]" style={{ color: "#9a3412" }}>
                                    Read under a number the customer gave that is not verified as theirs —
                                    confirm it is the same person before relying on this history.
                                </div>
                            )}
                            {profile.purchase_history?.partial && (
                                <div className="mb-2 text-[10px]" style={{ color: "#9a3412" }}>
                                    One of their numbers could not be checked — there may be more orders.
                                </div>
                            )}
                            <InsightRows rows={[
                                    {
                                        label: "Total orders",
                                        value:
                                            profile.total_orders ||
                                            customerOrders.length,
                                    },
                                    ...(profile.purchase_history
                                        ? [
                                              // collected and still-open money, each in its own
                                              // currency — never one figure across currencies
                                              {
                                                  label: `Collected (paid, of ${profile.orders_listed ?? 0} listed)`,
                                                  value: profile.purchase_history.collected.length
                                                      ? profile.purchase_history.collected
                                                            .map((c) => `${c.currency} ${c.amount.toLocaleString()} · ${c.orders}`)
                                                            .join("\n")
                                                      : "—",
                                              },
                                              {
                                                  label: "Open balance (unpaid)",
                                                  value: profile.purchase_history.open.length
                                                      ? profile.purchase_history.open
                                                            .map((c) =>
                                                                [
                                                                    c.orders ? `${c.currency} ${c.amount.toLocaleString()} · ${c.orders}` : "",
                                                                    c.balance_unknown_orders
                                                                        ? `${c.balance_unknown_orders} part-paid, balance not known (order total ${c.currency} ${(c.balance_unknown_order_total ?? 0).toLocaleString()})`
                                                                        : "",
                                                                ].filter(Boolean).join(" + "))
                                                            .join("\n")
                                                      : "—",
                                              },
                                              ...(profile.purchase_history.cancelled_orders
                                                  ? [
                                                        {
                                                            label: "Cancelled (not counted)",
                                                            value: String(profile.purchase_history.cancelled_orders),
                                                        },
                                                    ]
                                                  : []),
                                          ]
                                        : profile.paid_orders != null
                                          ? [
                                                {
                                                    label: `Paid (of ${profile.orders_listed ?? 0} listed)`,
                                                    value: profile.paid_orders,
                                                },
                                                {
                                                    label: "Unpaid / open",
                                                    value: profile.unpaid_orders ?? 0,
                                                },
                                            ]
                                          : []),
                                    {
                                        label: "Last order",
                                        value: lastOrder
                                            ? timeAgo(lastOrder.created_at)
                                            : profile.last_order_at
                                              ? timeAgo(profile.last_order_at)
                                              : "—",
                                    },
                                    {
                                        label: "Customer since",
                                        value: profile.first_seen_at
                                            ? fmtDate(profile.first_seen_at)
                                            : "—",
                                    },
                                ]}/>
                        </Section>

                        {profile.buying_rhythm && (
                            <Section title="Buying Rhythm" cardIcon={<CalendarClock size={15} aria-hidden/>}>
                                <InsightRows rows={[
                                        {
                                            label: "Buys",
                                            value: profile.buying_rhythm.cadence_label || "—",
                                        },
                                        {
                                            label: "Avg gap between orders",
                                            value: profile.buying_rhythm.avg_interval_days
                                                ? `${profile.buying_rhythm.avg_interval_days} days`
                                                : "—",
                                        },
                                        {
                                            label: "Since last order",
                                            value:
                                                profile.buying_rhythm.days_since_last != null
                                                    ? `${profile.buying_rhythm.days_since_last} days`
                                                    : "—",
                                        },
                                    ]}/>
                                {profile.buying_rhythm.overdue && (
                                    <p className="mt-3 rounded-lg bg-[#fff5e7] px-3 py-2 text-[10px] leading-relaxed text-[#9e4c00] dark:bg-[#362a22] dark:text-[#ffbf60]">
                                        Overdue · It’s been longer than their usual gap. A good moment to check in.
                                    </p>
                                )}
                            </Section>
                        )}

                        {customerOrders.length > 0 && (
                            <Section title="Top Products" cardIcon={<Package size={15} aria-hidden/>}>
                                {(() => {
                                    const products = new Map<string, {
                                        name: string; qty: number; totals: Map<string, number>;
                                    }>();
                                    for (const order of customerOrders) {
                                        const currency = order.currency_code?.trim().toUpperCase();
                                        for (const item of order.items ?? []) {
                                            const product = products.get(item.name)
                                                ?? {name: item.name, qty: 0, totals: new Map<string, number>()};
                                            product.qty += item.qty ?? item.quantity ?? 1;
                                            if (currency && item.total != null && Number.isFinite(item.total)) {
                                                product.totals.set(currency, (product.totals.get(currency) ?? 0) + item.total);
                                            }
                                            products.set(item.name, product);
                                        }
                                    }
                                    return [...products.values()]
                                        .sort((a, b) => b.qty - a.qty)
                                        .slice(0, 4)
                                        .map((item) => (
                                            <div
                                                key={item.name}
                                                className="flex items-start justify-between gap-3 border-b border-[#e4ebe6] py-2.5 first:pt-0 last:border-0 last:pb-0 dark:border-[#314359]"
                                            >
                                                <span className="min-w-0 flex-1 break-words text-xs leading-relaxed text-[#18332b] dark:text-[#f3faf6]">
                                                    {item.name}
                                                </span>
                                                <div className="text-right flex-shrink-0">
                                                    <div className="text-xs font-semibold tabular-nums text-[#18332b] dark:text-[#f3faf6]">
                                                        {[...item.totals].map(([currency, amount]) =>
                                                            <div key={currency}>{currency} {amount.toLocaleString()}</div>
                                                        )}
                                                    </div>
                                                    <div className="text-[10px] text-[#536b63] dark:text-[#b2c7c2]">
                                                        ×{item.qty}
                                                    </div>
                                                </div>
                                            </div>
                                        ));
                                })()}
                            </Section>
                        )}

                        {!contactWorkspace && !!profile.lead_score_breakdown?.length && <Section title="Lead Score Breakdown" cardIcon={<Gauge size={15} aria-hidden/>}>
                            {/* Straight from the API — the server owns the scoring,
                                so this panel can never drift from the ranking. */}
                            {profile.lead_score_breakdown.map((row) => (
                                <div key={row.label} className="mb-3 last:mb-0">
                                    <div className="mb-1.5 flex items-center justify-between gap-2">
                                        <span className="text-[10px] text-[#536b63] dark:text-[#b2c7c2]">
                                            {row.label}
                                        </span>
                                        <span className="shrink-0 text-xs font-semibold tabular-nums text-[#18332b] dark:text-[#f3faf6]">
                                            {row.pts}/{row.max}
                                        </span>
                                    </div>
                                    <div className="h-1.5 overflow-hidden rounded-full bg-[#eaf4ef] dark:bg-[#24384b]" aria-hidden="true">
                                        <div
                                            className="h-full rounded-full bg-[#168467] dark:bg-[#53d8ae]"
                                            style={{
                                                width: `${row.max ? (row.pts / row.max) * 100 : 0}%`,
                                            }}
                                        />
                                    </div>
                                </div>
                            ))}
                        </Section>}
                        </>}
                    </div>
                )}

                {activeTab === "activity" && !hideActivityTab && !workspace && (
                    <>
                        <CustomerTimeline conversationId={conversation.id} />
                        {showOrders && <Section title="Recent Orders">
                            {profile.hub_linked && (
                                <div
                                    className="mb-2 flex items-center gap-1.5 rounded-md px-2 py-1.5 text-[10px]"
                                    style={{
                                        backgroundColor: "#eef7e3",
                                        border: "1px solid #e2e8f0",
                                        color: "#3f6417",
                                    }}
                                    title="Matched to a shop customer by phone number — same person across the counter and WhatsApp"
                                >
                                    <span>📇</span>
                                    <span>
                                        Hub purchase history
                                        {profile.hub_contact?.customer_number ? ` · ${profile.hub_contact.customer_number}` : ""}
                                    </span>
                                </div>
                            )}
                            {customerOrders.length === 0 ? (
                                <p className="text-xs text-stone-400 text-center py-3">
                                    No orders yet
                                </p>
                            ) : (
                                <div className="space-y-2">
                                    {customerOrders.slice(0, 5).map((o) => (
                                        <div
                                            key={o.id}
                                            className="p-2.5 rounded-lg"
                                            style={{
                                                backgroundColor: "white",
                                                border: "1px solid #f1f5f9",
                                            }}
                                        >
                                            <div className="flex items-center justify-between mb-1">
                                                <span
                                                    className={`text-[10px] font-bold px-1.5 py-0.5 rounded ${
                                                        o.status === "delivered"
                                                            ? "bg-emerald-50 text-emerald-700"
                                                            : o.status ===
                                                                "confirmed"
                                                              ? "bg-blue-50 text-blue-700"
                                                              : o.status ===
                                                                  "cancelled"
                                                                ? "bg-red-50 text-red-600"
                                                                : "bg-amber-50 text-amber-700"
                                                    }`}
                                                >
                                                    {o.status}
                                                </span>
                                                <span className="text-[10px] text-stone-400">
                                                    {timeAgo(o.created_at)}
                                                </span>
                                            </div>
                                            <div
                                                className="text-xs font-semibold"
                                                style={{ color: "#16270c" }}
                                            >
                                                {moneyLabel(o.total ?? o.subtotal, o.currency_code)}
                                            </div>
                                            <div
                                                className="text-[10px] mt-0.5 truncate"
                                                style={{ color: "#334155" }}
                                            >
                                                {(o.items || [])
                                                    .map((i) => i.name)
                                                    .join(", ") || "—"}
                                            </div>
                                        </div>
                                    ))}
                                </div>
                            )}
                        </Section>}

                        <Section title="Channel History">
                            {(profile.channels || []).map((ch) => (
                                <div
                                    key={ch.channel + ch.identifier}
                                    className="flex items-start gap-2 py-2 border-b border-stone-50 last:border-0"
                                >
                                    <span className="text-base">
                                        <ChannelBadge channel={ch.channel} />
                                    </span>
                                    <div className="flex-1 min-w-0">
                                        <div
                                            className="text-xs font-semibold capitalize"
                                            style={{ color: "#16270c" }}
                                        >
                                            {ch.channel}
                                        </div>
                                        <div className="text-[10px] text-stone-400">
                                            {ch.conversation_count} conversation
                                            {ch.conversation_count !== 1
                                                ? "s"
                                                : ""}
                                        </div>
                                        <div className="text-[10px] text-stone-400">
                                            First:{" "}
                                            {ch.first_seen
                                                ? fmtDate(ch.first_seen)
                                                : "—"}{" "}
                                            · Last:{" "}
                                            {ch.last_seen
                                                ? timeAgo(ch.last_seen)
                                                : "—"}
                                        </div>
                                    </div>
                                </div>
                            ))}
                        </Section>
                    </>
                )}
            </div>

            {/* Made-to-order enquiry (measurement form → hub production) */}
            {enquiry && (
                <div className="px-4 py-3 bg-white" style={{ borderTop: "1px solid #e2e8f0" }}>
                    <div
                        className="text-[10px] font-bold uppercase tracking-widest mb-2"
                        style={{ color: "#334155" }}
                    >
                        🧵 Made-to-order request
                    </div>
                    <div className="rounded-lg p-2.5" style={{ background: "#f0f9ec", border: "1px solid #dde8d5" }}>
                        <div className="text-xs font-semibold" style={{ color: "#1a2e0f" }}>
                            {enquiry.product_name || "Custom item"}
                        </div>
                        {Object.keys(enquiry.measurements || {}).length > 0 && (
                            <div className="text-[10px] mt-1 leading-relaxed" style={{ color: "#3a5c28" }}>
                                {Object.entries(enquiry.measurements)
                                    .map(([k, v]) => `${k}: ${v}`)
                                    .join(" · ")}
                            </div>
                        )}
                        {enquiry.notes && (
                            <div className="text-[10px] mt-1" style={{ color: "#3a5c28" }}>
                                Notes: {enquiry.notes}
                            </div>
                        )}
                        {enquiry.status === "pushed" ? (
                            <div className="text-[10px] mt-2 font-semibold" style={{ color: "#427425" }}>
                                ✓ In production{enquiry.hub_order_number ? ` · ${enquiry.hub_order_number}` : ""}
                            </div>
                        ) : enquiry.status === "declined" ? (
                            <div className="text-[10px] mt-2" style={{ color: "#94a3b8" }}>
                                Dismissed
                            </div>
                        ) : (
                            <>
                                <div className="flex gap-1.5 mt-2">
                                    <button
                                        onClick={pushProduction}
                                        disabled={pushing || !enquiry.pushable}
                                        className="flex-1 text-[10px] font-semibold py-1.5 rounded-lg text-white transition-colors disabled:opacity-60"
                                        style={{ background: pushing ? "#9db98a" : "#589b31" }}
                                    >
                                        {pushing ? "Sending…" : "→ Push to production"}
                                    </button>
                                    <button
                                        onClick={declineProduction}
                                        className="text-[10px] font-semibold py-1.5 px-2.5 rounded-lg"
                                        style={{ background: "#f8fafc", color: "#64748b", border: "1px solid #e2e8f0" }}
                                    >
                                        Dismiss
                                    </button>
                                </div>
                                {!enquiry.pushable && (
                                    <div className="text-[10px] mt-1.5" style={{ color: "#94a3b8" }}>
                                        No linked hub product — set this order up in the hub manually.
                                    </div>
                                )}
                            </>
                        )}
                    </div>
                </div>
            )}

            </SidebarDetails>
        </div>
    );
}
