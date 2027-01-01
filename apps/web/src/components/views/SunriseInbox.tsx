import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { CalendarClock, History, Link2, Unlink, MessageCircle, Package, WalletCards, ReceiptText, ScanSearch, Truck, ArrowDownWideNarrow, ArrowUpRight, BadgeCheck, WifiOff, RefreshCw, Clock3, LockKeyhole, Phone, UserRound, LayoutGrid, MessagesSquare, Search, X } from "lucide-react";
import type { ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Avatar } from "@/components/ui/Avatar";
import { apiErrorInfo, conversationsApi, type CustomerGlance, type InboxSummary, type PaymentEvidence, type PendingQuotation,
    type PaymentTransaction, type PaymentTransactionFilters, type PaymentTransactionResults } from "@/lib/api";
import { CHANNEL_CONFIG } from "@/lib/channels";
import { countryFlag, countryName, displayName, formatPhone } from "@/lib/utils";
import type { Inbox } from "@/hooks/useInbox";
import type { Channel, Conversation, Message } from "@/types";
import { chatNumber, handlingLabel } from "@/lib/customerFacts";
import { threadEvidence } from "@/lib/customerJourney";
import { splitEvidence, closedReport, hubStatus, dispatchPriority, hubOrderHref, hubRecordHref, knownOrderReference, isPaymentQueue, paymentQueueRows, type PaymentQueue } from "@/lib/inboxEvidence";
import { HubOrderLink } from "./CustomerJourney";
import s from "./SunriseInbox.module.css";

export function InboxReviewSheet({title, subtitle, close, children}: {
    title: string; subtitle: string; close: () => void; children: ReactNode;
}) {
    return <Dialog open onOpenChange={open => { if (!open) close(); }}>
        <DialogContent className={s.reviewSheet}>
            <DialogTitle>{title}</DialogTitle>
            <DialogDescription>{subtitle}</DialogDescription>
            {children}
        </DialogContent>
    </Dialog>;
}

export function PurchaseHistorySheet({id, agentId, subtitle, close, repeatWork}: {
    id: string; agentId?: string; subtitle: string; close: () => void; repeatWork?: boolean;
}) {
    const history = usePurchaseHistory(id, agentId, repeatWork);
    return <InboxReviewSheet title="Purchase history" subtitle={subtitle} close={close}>
        <PurchaseHistory history={history}/>
        <div className={s.paymentSheetActions} data-footer><button type="button" onClick={close}>Done</button></div>
    </InboxReviewSheet>;
}

const orderDate = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Africa/Nairobi", day: "numeric", month: "short", year: "numeric",
});

export function usePurchaseHistory(id?: string, agentId?: string, repeatWork = false) {
    return useQuery({
        queryKey: ["inbox-purchases", agentId, id, repeatWork],
        enabled: !!id,
        queryFn: () => repeatWork ? conversationsApi.repeatPurchases(id!) : conversationsApi.glance(id!, true),
        retry: false,
        gcTime: 0,
    });
}

type PurchaseQuery = ReturnType<typeof usePurchaseHistory>;

export function purchaseCount(history: CustomerGlance | null | undefined) {
    return history?.purchases ? history.collected.reduce((count, group) => count + group.orders, 0) : null;
}

export function purchaseAmount(currency: string, value: number) {
    if (!/^[A-Z]{3}$/.test(currency)) return amount(undefined, undefined);
    return new Intl.NumberFormat("en-KE", {
        style: "currency", currency, currencyDisplay: currency === "USD" ? "narrowSymbol" : "code",
    }).format(value);
}

export function PurchaseHistory({history}: {history: PurchaseQuery}) {
    const data = history.data;
    if (history.isError) return <p role="alert">Couldn’t load purchase history.{" "}
        <button type="button" onClick={() => void history.refetch()}>Retry</button>
    </p>;
    if (history.isPending) return <p role="status">Loading purchases…</p>;
    if (!data?.purchases) return <p>Verified purchase history is unavailable.</p>;
    if (!data.purchases.length) return <p>No completed purchases in Hub.</p>;
    const count = purchaseCount(data);
    const purchases = [...data.purchases].sort((a, b) =>
        (Date.parse(b.at ?? "") || 0) - (Date.parse(a.at ?? "") || 0)
    );
    return <>
        {data.collected.map(group => <div className={s.purchaseTotal} key={group.currency}>
            <div><span>{data.purchases_truncated ? "Listed paid" : "Total paid"} · {group.currency}</span>
                <strong>{purchaseAmount(group.currency, group.amount)}</strong>
            </div>
            <span data-payment-tag>{group.orders} paid {group.orders === 1 ? "order" : "orders"}</span>
        </div>)}
        <div className={s.purchaseColumns}><span>Order / date</span><span>Paid amount</span></div>
        <ul className={`${s.reviewLines} ${s.purchaseRows}`}>{purchases.map((order, index) => {
            const href = hubRecordHref("order", order.hub_id);
            const label = order.number || "Order";
            return <li key={order.hub_id ?? `${label}:${index}`}>
                <span>{href ? <a href={href} target="_blank" rel="noopener noreferrer" className={s.purchaseLink}>{label}</a>
                    : <strong>{label}</strong>}<br/>
                    {order.at && Number.isFinite(Date.parse(order.at))
                        ? <time dateTime={order.at}>{orderDate.format(new Date(order.at))}</time> : "Date unavailable"}
                </span>
                <strong>{purchaseAmount(order.currency, order.amount)}</strong>
            </li>;
        })}</ul>
        {count != null && purchases.length < count && <p>Showing {purchases.length} of {count} paid orders.</p>}
        {data.purchases_truncated && <p>Hub returned partial purchase history.</p>}
    </>;
}

const tabs = [
    ["all", "ALL", "All chats", "All chats, everyone"],
    ["yours", "Me", "Assigned to me", "Chats assigned to you"],
    ["returning", "Repeat", "Repeat customers", "Open chats needing staff action from verified repeat buyers"],
    ["attention", "Action", "Action needed", "Unread chats that need staff"],
    ["pending", "Pending", "Pending work", "Urgent quotation requests and unmatched payment reports"],
    ["paid", "Paid", "Paid", "Verified payments with orders still open in Hub"],
    ["confirm", "Confirm", "Confirm payments", "Matched payments that need Hub approval or clearing"],
] as const;
export type Queue = typeof tabs[number][0];
export type Owner = "all" | "yours";

function Country({ iso, fallback, hideFlag }: {iso?: string | null; fallback?: string | null; hideFlag?: boolean}) {
    const code = iso?.trim().toUpperCase();
    const valid = code && /^[A-Z]{2}$/.test(code);
    const label = valid ? countryName(code) : fallback?.trim();
    if (!label) return null;
    const flag = countryFlag(code);
    return <span className={s.country}>{flag && !hideFlag && <span aria-hidden>{flag}</span>}{label}</span>;
}

function Handler({ conversation, agent, handler = conversation, locked, full }: {
    conversation: Conversation; agent?: string; handler?: Conversation; locked?: boolean; full?: boolean;
}) {
    const { label, mine, assigned } = handlingLabel(handler, agent);
    return <span className={s.handler} data-mine={mine}
        title={locked ? "This colleague must release or transfer the chat first" : undefined}>
        {locked ? <LockKeyhole size={13} aria-label="Locked"/> : handler.intercept_mode === "ai"
            ? <span className={s.neemaIcon} aria-hidden/>
            : <UserRound size={13} aria-hidden/>}
        {full && assigned ? <span><span className={s.by}>Handled by </span>{mine ? "you" : label}</span> : label}
        {handler.channel !== conversation.channel && <span>· {CHANNEL_CONFIG[handler.channel]?.label || handler.channel}</span>}
    </span>;
}

export function CustomerFacts({ conversation, agent, handler = conversation, locked, full, hideCountry, hideFlag, hideHandler, inboxRow, phone, phoneUnverified }: {
    conversation: Conversation; agent?: string; handler?: Conversation; locked?: boolean; full?: boolean;
    hideCountry?: boolean; hideFlag?: boolean; hideHandler?: boolean; inboxRow?: boolean; phone?: string; phoneUnverified?: boolean;
}) {
    // The CRM starts unstaged leads at New. Pickup is channel-specific.
    const stage = conversation.lead_stage?.trim() || "new";
    return <span className={s.facts}>
        {!hideCountry && <Country iso={conversation.country_iso} fallback={conversation.country} hideFlag={hideFlag}/>}
        {phone && <span className={s.rowPhone}
            title={phoneUnverified ? "Shared in chat · Unverified" : undefined}>
            <Phone size={12} aria-hidden/><bdi dir="ltr">{phone}</bdi>
            {phoneUnverified && <small className="text-[10px]">Unverified</small>}
        </span>}
        <span className={s.stage} data-stage={stage} title={`Lead stage: ${stage}`}>
            {inboxRow && stage === "new" ? "New lead" : stage.replace(/_/g, " ")}
        </span>
        {!hideHandler && <Handler conversation={conversation} agent={agent} handler={handler} locked={locked} full={full}/>}
    </span>;
}

export function StaffPaymentReportAction({message, canManage, busy, mark}: {
    message: Message; canManage: boolean; busy: string | null; mark: (message: Message) => void;
}) {
    if (!canManage || message.direction !== "inbound" || message.sender !== "user" || message.isNote ||
        (message.meta?.kind && !["plain", "reply", "voicemail"].includes(message.meta.kind))) return null;
    const hasWords = message.media_type === "audio" ? message.transcript_status === "done" && !!message.text?.trim()
        : message.media_type ? !!message.media_caption?.trim() : !!message.text?.trim();
    if (!hasWords) return null;
    return <button type="button" disabled={busy !== null} onClick={() => mark(message)}
        title={message.staff_payment_report ? "Remove the staff payment report" : "Send this customer payment report to Pending"}
        className="text-inherit hover:underline font-medium disabled:opacity-50">
        {busy === message.id ? "Saving…" : message.staff_payment_report ? "Unflag payment" : "Flag payment"}
    </button>;
}

export function ThreadIdentity({ conversation: c, agent, locked, onProfile, compact }: {
    conversation: Conversation; agent?: string; locked: boolean; onProfile?: () => void; compact?: boolean;
}) {
    const phone = formatPhone(c.contact_phone || chatNumber(c));
    const name = displayName(c.name, phone);
    const duplicate = phone && name.replace(/\D/g, "") === phone.replace(/\D/g, "") && !/\p{L}/u.test(name);
    const countryCode = c.country_iso?.trim().toUpperCase();
    const country = c.country?.trim() || (countryCode ? countryName(countryCode) : null);
    const flag = countryFlag(countryCode);
    const channel = <>
        <ChannelIcon channel={c.channel}/>
        <span className="sr-only">{CHANNEL_CONFIG[c.channel]?.label || c.channel}</span>
    </>;
    return <div className={s.identity}>
        <div className={s.photo}>
            <Avatar name={name} customerKey={c.person_id || c.id} src={c.avatar_url} size={44}/>
            {flag && <span className={s.avatarFlag} aria-hidden>{flag}</span>}
            {compact && <span className={s.avatarChannel}>{channel}</span>}
        </div>
        <div className={s.contact}>
            {onProfile ? <button className={s.customerName} onClick={onProfile} title="View customer profile">{name}</button>
                : <strong className={s.customerName}>{name}</strong>}
            {compact && (country || (phone && !duplicate)) && <div className={s.contactLine}>
                {country && <span>{country}</span>}
                {phone && !duplicate && <bdi dir="ltr">{phone}</bdi>}
            </div>}
            <div className={s.identityMeta}>
                <CustomerFacts conversation={c} agent={agent} locked={locked} full hideCountry={compact} hideFlag hideHandler={!compact}/>
            </div>
            {!compact && <div className={s.contactLine}>
                {channel}
                {phone && !duplicate && <bdi dir="ltr">{phone}</bdi>}
                <Handler conversation={c} agent={agent} locked={locked} full/>
            </div>}
        </div>
    </div>;
}

export function ChannelIcon({ channel }: {channel: string}) {
    return <span className={s.icon} data-channel={channel} aria-hidden>
        {channel === "all" ? <LayoutGrid/> : CHANNEL_CONFIG[channel as Channel]?.icon}
    </span>;
}

export function InboxHealth({ inbox }: { inbox?: Inbox }) {
    if (!inbox) return null;
    const { offline, reconnecting, pageError, badgeError, visibleIds } = inbox;
    if (!offline && !pageError && !badgeError && !reconnecting) return null;
    const problem = offline ? "Offline" : pageError ? "Couldn’t refresh chats"
        : badgeError ? "Counts may be out of date" : "Reconnecting to live updates…";
    return <div className={s.health} role="status">
        {offline ? <WifiOff size={15}/> : <RefreshCw size={14}/>}
        <span>{problem}{(offline || pageError) && visibleIds.size > 0 ? " · Showing saved chats" : ""}</span>
        {(offline || pageError || badgeError) && <button onClick={inbox.refresh}>Retry</button>}
    </div>;
}

export function SalesSummary({ id, allowed, panel, usePanel }: {
    id: string; allowed: boolean; panel?: CustomerGlance; usePanel: boolean;
}) {
    const [data, setData] = useState<CustomerGlance | null>(null);
    const [failed, setFailed] = useState(false);
    const [retry, setRetry] = useState(0);
    useEffect(() => {
        if (!allowed || usePanel) return;
        let current = true;
        setFailed(false);
        setData(null);
        // Avoid unnecessary Hub reads when staff quickly scroll between chats.
        const timer = window.setTimeout(() => {
            conversationsApi.glance(id).then(value => {
                if (current) setData(value);
            }).catch(() => { if (current) setFailed(true); });
        }, 250);
        return () => { current = false; window.clearTimeout(timer); };
    }, [id, allowed, usePanel, retry]);
    const facts = usePanel ? panel : data;
    if (!allowed) return null;
    if (!usePanel && failed) return <button className={s.stats} onClick={()=>setRetry(n=>n+1)}>Customer summary unavailable · Retry</button>;
    if (!facts) return null;
    const money = (facts.collected ?? []).filter(m => /^[A-Z]{3}$/.test(m.currency) && Number.isFinite(m.amount) && m.amount > 0);
    const orders = money.reduce((n,m)=>n+m.orders,0);
    return <>
        {facts.lead_score != null && <div className={`${s.stats} ${s.scoreStats}`} aria-label="Lead score">
            <span className={s.leadScore}>Lead score <b>{facts.lead_score}/100</b></span>
        </div>}
        {(orders > 0 || money.length > 0) && <div className={`${s.stats} ${s.salesStats}`} aria-label="Sales summary">
            {orders > 0 && <span>Past purchases <b>{orders}</b></span>}
            {money.map(m=><span key={m.currency}>Collected <b>{m.currency} {m.amount.toLocaleString("en-KE",{maximumFractionDigits:2})}</b></span>)}
        </div>}
    </>;
}

interface PaymentPage {
    agent: string;
    items: PaymentEvidence[];
    incomplete: boolean;
    unchecked?: number | null;
    before: number | null;
    error?: boolean;
    refreshing?: boolean;
}

export function usePayments(agent: string | undefined, open: boolean) {
    const [data, set] = useState<PaymentPage>();
    const request = useRef<AbortController | null>(null);
    const loadedAgent = useRef<string | undefined>(undefined);
    const read = useCallback(async (previous?: PaymentPage) => {
        if (!agent) return;
        request.current?.abort();
        const controller = new AbortController();
        request.current = controller;
        const {signal} = controller;
        set(old => old?.agent === agent ? {...old, refreshing:true} : undefined);
        try {
            // Cache-only reads can show waiting reports before Hub verifies the queue.
            // The server requires a live check before emitting a Paid order.
            if (open && !previous && loadedAgent.current !== agent) {
                const snapshot = await conversationsApi.paymentReview(false, undefined, signal);
                if (signal.aborted) return;
                loadedAgent.current = agent;
                set({...snapshot, agent, refreshing:true});
            }
            const page = await conversationsApi.paymentReview(open, previous?.before ?? undefined, signal);
            if (signal.aborted) return;
            loadedAgent.current = agent;
            set({agent, items:[...(previous?.items ?? []), ...page.items], before:page.before,
                unchecked:page.unchecked, incomplete:page.incomplete || !!previous?.incomplete});
        } catch {
            // Do not display a stale approval after a failure or an access change.
            if (!signal.aborted) {
                loadedAgent.current = undefined;
                set({agent, items:[], before:null, incomplete:true, error:true});
            }
        } finally {
            if (request.current === controller) request.current = null;
        }
    }, [agent, open]);

    useEffect(() => {
        if (!agent) { loadedAgent.current = undefined; set(undefined); return; }
        void read();
        // Never crawl the entire Hub on a poll. Older pages are staff initiated.
        const refresh = () => {
            if (!document.hidden && !request.current) void read();
        };
        const timer = window.setInterval(refresh, open ? 30000 : 180000);
        document.addEventListener("visibilitychange", refresh);
        window.addEventListener("online", refresh);
        return () => {
            request.current?.abort();
            request.current = null;
            window.clearInterval(timer);
            document.removeEventListener("visibilitychange", refresh);
            window.removeEventListener("online", refresh);
        };
    }, [agent, read]);

    const current = data?.agent === agent ? data : undefined;
    const items = current?.items;
    const lists = useMemo(() => splitEvidence((items ?? []).filter(r =>
        r.order || r.quote?.trim() || (r.hub_payment_pending && r.hub_id && r.reference))), [items]);
    const closed = useMemo(() => (items ?? []).filter(closedReport), [items]);
    return {...lists, closed, incomplete: current?.incomplete ?? true, loading: !current, refreshing: !!current?.refreshing,
        ready: !!current && !current.error,
        unchecked:current?.unchecked, error: current?.error, more: !!current?.before,
        moreOrders: () => { if (current?.before && !request.current) void read(current); },
        refresh: () => void read()};
}

export function PhoneInboxIcon({ name }: {name: string}) {
    return <i aria-hidden="true" className={s.phoneIcon}
        style={{maskImage: `url(/inbox/phone/${name}.svg)`}}/>;
}


type Payments = ReturnType<typeof usePayments>;
export function visibleInboxTabs(payments: Payments, allowed: boolean, summary: InboxSummary | null,
                                 repeat?: {count: number; incomplete: boolean}, quotationCount = 0, keepPaymentQueues = false) {
    // Retain the last count while refreshing. Partial results cannot prove that a queue is empty.
    const count = (key: PaymentQueue) => payments.ready ? paymentQueueRows(payments, key).length : undefined;
    const counts = {all: summary?.total, yours: summary?.owners?.yours ?? summary?.yours, returning: repeat?.count, attention: summary?.needs,
        pending: quotationCount ? (count("pending") ?? 0) + quotationCount : count("pending"), paid: count("paid"), confirm: count("confirm")};
    return tabs.flatMap(([key, short, label, hint]) => {
        if (!allowed && (key === "returning" || isPaymentQueue(key))) return [];
        const n = counts[key];
        const partial = isPaymentQueue(key) && (payments.more || payments.incomplete ||
            (key === "pending" && quotationCount > 0 && !payments.ready)) || key === "returning" && repeat?.incomplete;
        if (key !== "all" && n === 0 && !partial && !(keepPaymentQueues && isPaymentQueue(key))) return [];
        const display = n == null || (n === 0 && partial) ? "–" : n > 999 ? "999+" : partial ? n + "+" : n;
        return [{key, short, label, hint, display}];
    });
}

export function SunriseTabs({queue, choose, badges, summary, thread = false, phone = false, scope}: {
    queue: Queue; choose:(q:Queue)=>void; badges: ReturnType<typeof visibleInboxTabs>;
    summary: InboxSummary|null; thread?:boolean; phone?: boolean; scope?: string;
}) {
    const queueTitle = queue === "all" ? "Chats" : tabs.find(([key]) => key === queue)?.[1];
    return <div className={thread ? s.compact : s.mast} data-phone-queues={phone}>
        {!thread && <div className={s.heading}>
            <h1>{scope ? queueTitle ?? "Inbox" : isPaymentQueue(queue) ? "Payment review" : "Inbox"}</h1>
            {scope ? <span>{scope}</span> : summary && <span title="Human-held conversations across all channels">{summary.human} live</span>}
        </div>}
        <nav className={s.tabs} aria-label="Inbox views">
            {badges.map(({key, short, label, hint, display}) =>
                <button key={key} data-view={key} aria-pressed={key===queue} onClick={()=>choose(key)}
                    title={hint}
                    aria-label={label + (display === "–" ? ", count unavailable" : ", " + display)}>
                    {short}
                    <span className={s.queueCount}>{display}</span>
                </button>)}
        </nav>
    </div>;
}

export function InboxSearch({payments = false, pinned = false, value, change}: {
    payments?: boolean; pinned?: boolean; value: string; change: (value: string) => void;
}) {
    const [expanded, expand] = useState(false);
    const trigger = useRef<HTMLButtonElement>(null);
    const input = useRef<HTMLInputElement>(null);
    const label = pinned ? "Search conversations" : payments ? "Search name or order" : "Search chats";
    const open = pinned || expanded || !!value;
    function close() {
        change("");
        expand(false);
        requestAnimationFrame(() => trigger.current?.focus());
    }
    return <>
        {!pinned && <button ref={trigger} type="button" data-tool="search" title={label} aria-label={label} aria-expanded={open}
            onClick={() => {
                if (open) input.current?.focus();
                else expand(true);
            }}><Search size={17}/></button>}
        {open && <div className={s.search}>
            <Search size={16}/>
            {/* Keep password managers from mistaking this for the sign-in email. */}
            <input ref={input} type="search" name={payments ? "payment-search" : "chat-search"}
                inputMode="search" enterKeyHint="search" autoComplete="off" autoCorrect="off"
                autoCapitalize="none" spellCheck={false} data-1p-ignore data-lpignore="true"
                data-form-type="other" autoFocus={expanded} value={value} onChange={e=>change(e.target.value)}
                onKeyDown={e=>{if (e.key==="Escape") {e.preventDefault();close();}}}
                placeholder={label} aria-label={label}/>
            {(!pinned || value) && <button type="button" aria-label={value ? "Clear search" : "Close search"} onClick={close}><X size={17}/></button>}
        </div>}
    </>;
}

const deskTime = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Africa/Nairobi", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
});

const paymentSources = [
    ["all", "All"], ["web", "Web"], ["whatsapp", "WhatsApp"], ["chat_till", "Chat Till"], ["invoice", "Invoices"],
] as const;
type PaymentSource = typeof paymentSources[number][0];
const sourceNames: Record<PaymentTransaction["source"], string> = {
    web: "Web", whatsapp: "WhatsApp", chat_till: "Chat Till", invoice: "Invoice", other: "Hub",
};
const transactionFeedback: Record<PaymentTransactionResults["state"], string> = {
    ok: "Matched using the customer’s verified phone number.",
    no_phone: "This customer needs a verified phone number before Neema can find their transactions.",
    shared_phone: "This number belongs to multiple Hub records. Check the customer in Hub before linking.",
    invalid_reference: "Check the format of the order, invoice or receipt number and try again.",
    receipt_matched: "One transaction matches the verified phone and receipt.",
    reference_conflict: "The order or invoice number points to a different transaction. Check both numbers.",
    receipt_conflict: "This receipt appears on multiple transactions. Resolve the duplicate in Hub before linking.",
    receipt_unmatched: "No receipt matched this customer. Check the receipt number or payment transaction code.",
    receipt_unavailable: "Neema couldn’t verify this receipt. Check the printed receipt or transaction in Hub.",
};
const transactionBatch = 6;

function paymentLookupError(error: unknown, saving = false) {
    const {code, detail, status} = apiErrorInfo(error);
    const state = code || detail;
    if (state && Object.hasOwn(transactionFeedback, state)) {
        return transactionFeedback[state as PaymentTransactionResults["state"]];
    }
    if (state === "hub_receipt_lookup_forbidden") return "Hub has not enabled receipt verification for Neema. Ask an administrator to check the integration access.";
    if (status === 403) return "You need order management access to review Hub transactions.";
    if (status === 404) return "This payment report is no longer available. Refresh the Inbox.";
    if (status === 409) return "The report or order changed. Refresh it before saving again.";
    return saving && status !== 503
        ? "Couldn’t save the receipt. Try again."
        : "Hub couldn’t complete the lookup. Try again.";
}

function SaveReceiptCode({row, code, change, refresh, findOrder}: {
    row: PaymentEvidence; code: string; change: (value: string) => void; refresh: () => void;
    findOrder?: (reference: string) => void;
}) {
    const [saving, setSaving] = useState(false);
    const [feedback, setFeedback] = useState<{text: string; error?: boolean; version?: string | null}>();
    const orderReference = knownOrderReference(code, row.hub_id ? row.reference : undefined);
    return <form className={s.receiptSave} aria-label="Save receipt" onSubmit={async event => {
        event.preventDefault();
        if (!row.claim_id || !code.trim() || saving) return;
        if (orderReference) {
            findOrder?.(orderReference);
            return;
        }
        setSaving(true);
        setFeedback(undefined);
        try {
            await conversationsApi.linkPayment(row.claim_id, row.hub_id ?? null, row.linked_by_staff ? row.hub_id : undefined,
                {reference: row.hub_id ? row.reference ?? "" : "", receipt: code.trim()}, row.link_version);
            change("");
            setFeedback({text: "Receipt linked. Checking the payment status…", version: row.link_version});
            refresh();
        } catch (error) {
            setFeedback({text: paymentLookupError(error, true), error: true});
        } finally {
            setSaving(false);
        }
    }}>
        <label>Receipt or transaction code
            <input type="text" value={code} maxLength={255} autoComplete="off" autoCapitalize="characters"
                spellCheck={false} disabled={saving}
                onChange={event => { change(event.currentTarget.value); setFeedback(undefined); }}/>
        </label>
        <button type="submit" disabled={!code.trim() || saving || (!!orderReference && !findOrder)}>{saving ? "Saving…" : orderReference && findOrder ? "Find order" : "Save receipt"}</button>
        {orderReference && <p>Hub’s order receipt PDF uses this number for the whole order. Use the payment reference in the PDF or an issued payment receipt number to verify this report.</p>}
        {feedback && (feedback.error || feedback.version === row.link_version) &&
            <p role={feedback.error ? "alert" : "status"}>{feedback.text}</p>}
    </form>;
}

function HubTransaction({value}: {value?: PaymentEvidence["hub_transaction"]}) {
    const labels = [value?.status, value?.approval].flatMap(item => item ? [item.replaceAll("_", " ")] : []);
    return labels.length > 0 ? <span className={s.transactionStatus}>Hub transaction · {labels.join(" · ")}</span> : null;
}

function TransactionPicker({claim, previous, linkVersion, cancel, refresh, receipt = "", reference = "", knownReference, backLabel = "Cancel"}: {
    claim: string; previous?: number; linkVersion?: string | null; cancel: () => void; refresh: () => void;
    receipt?: string; reference?: string; knownReference?: string | null; backLabel?: string;
}) {
    const [form, editForm] = useState<PaymentTransactionFilters>({reference, receipt});
    const [filters, search] = useState<PaymentTransactionFilters>({reference, receipt});
    const [filtersSource, filter] = useState<PaymentSource>("all");
    const [visible, show] = useState(transactionBatch);
    const [selected, select] = useState<number>();
    const [saving, save] = useState(false);
    const [linkError, setLinkError] = useState("");
    const heading = useRef<HTMLElement>(null);
    useEffect(() => { heading.current?.focus(); }, []);
    const query = useQuery({
        queryKey: ["claim-transactions", linkVersion, claim, filters],
        queryFn: () => conversationsApi.paymentTransactions(claim, filters),
        staleTime: 0,
        gcTime: 0,
        retry: false,
    });
    const data = query.data;
    const changed = form.reference.trim() !== filters.reference || form.receipt.trim() !== filters.receipt;
    const candidates = (data?.orders ?? []).filter(row => !filters.receipt || row.selectable);
    const hasSourceFilters = new Set(candidates.map(row => row.source)).size > 1;
    const displayed = candidates.filter(row =>
        filtersSource === "all" || filtersSource === "invoice" && !!row.invoice || row.source === filtersSource);
    const chosen = displayed.find(row => row.id === selected && row.selectable);
    const loading = query.isPending || query.isFetching;
    const submit = async () => {
        if (!chosen || saving || changed || query.isError || loading) return;
        save(true);
        setLinkError("");
        try {
            await conversationsApi.linkPayment(claim, chosen.id, previous, filters, linkVersion);
            cancel();
            refresh();
        } catch (error) {
            setLinkError(paymentLookupError(error, true));
            select(undefined);
            void query.refetch();
        } finally {
            save(false);
        }
    };
    return <section className={s.transactionPicker} aria-label="Find Hub transaction">
        <header ref={heading} tabIndex={-1}>
            <strong><ScanSearch size={16} aria-hidden/> Find Hub transaction</strong>
        </header>
        <form className={s.transactionSearch} onSubmit={event => {
            event.preventDefault();
            if (saving || loading && !changed) return;
            select(undefined); show(transactionBatch); filter("all"); setLinkError("");
            const knownOrder = knownOrderReference(form.receipt, knownReference);
            const reference = form.reference.trim();
            if (knownOrder && (!reference || reference.toUpperCase() === knownOrder.toUpperCase())) {
                const orderSearch = {reference: knownOrder, receipt: ""};
                editForm(orderSearch);
                if (filters.reference === orderSearch.reference && !filters.receipt) void query.refetch();
                else search(orderSearch);
            } else if (changed) search({reference, receipt: form.receipt.trim()});
            else void query.refetch();
        }}>
            <label>Order or invoice number
                <input type="search" value={form.reference} maxLength={64} autoComplete="off"
                    onChange={e => editForm({...form, reference: e.target.value})} disabled={saving}/>
            </label>
            <label>Receipt or transaction code
                <input type="search" value={form.receipt} maxLength={255} autoComplete="off"
                    onChange={e => editForm({...form, receipt: e.target.value})} disabled={saving}/>
            </label>
            <button type="submit" disabled={saving || loading && !changed}><Search size={16} aria-hidden/> Search Hub</button>
        </form>
        {loading ? <p role="status">Checking Hub…</p> : query.isError ?
            <p role="alert">{paymentLookupError(query.error)}</p> : data && <>
            <p role="status">{changed ? "Search Hub to apply the new details." : transactionFeedback[data.state]}</p>
            {!changed && candidates.length > 0 && <>
                {hasSourceFilters && <label className={s.transactionSource}>Transaction source
                    <select value={filtersSource} disabled={saving} onChange={event => {
                        filter(event.currentTarget.value as PaymentSource);
                        show(transactionBatch);
                        select(undefined);
                    }}>
                        {paymentSources.filter(([key]) => key === "all" ||
                            candidates.some(row => row.source === key || key === "invoice" && row.invoice))
                            .map(([key, label]) => <option value={key} key={key}>{label}</option>)}
                    </select>
                </label>}
                <fieldset className={s.transactionList} disabled={saving || changed}>
                    <legend>Choose an order <span>{displayed.length} found</span></legend>
                    <div className={s.transactionRows}>
                    {displayed.slice(0, visible).map(row => <label key={row.id} data-selected={row.id === selected}>
                        <input name={`payment-order-${claim}`} type="radio" disabled={!row.selectable}
                            checked={row.id === selected} onChange={() => select(row.id)}/>
                                <span className={s.transactionIdentity}>
                                    <span className={s.transactionLine}>
                                        <strong>{row.number}</strong>
                                        <b>{amount(row.currency ?? undefined, row.amount ?? undefined)}</b>
                                    </span>
                                    <span className={s.transactionMeta}>
                                        <span>{sourceNames[row.source]}{row.invoice && ` · ${row.invoice}`}</span>
                                        {row.at && Number.isFinite(Date.parse(row.at)) && <time dateTime={row.at}>{orderDate.format(new Date(row.at))}</time>}
                                        {row.match === "receipt" ? <span data-match="receipt">Receipt match</span>
                                            : !row.selectable && filters.receipt ? <span>Receipt unverified</span>
                                            : row.status && <span className={s.transactionState}>{row.status.replaceAll("_", " ")}</span>}
                                    </span>
                            {row.report_reference && <span data-match="report">Order on this report</span>}
                            {row.after_report && <span data-match="later">Order created after this report</span>}
                                    {row.match === "receipt" && <HubTransaction value={row.hub_transaction}/>}
                        </span>
                    </label>)}
                    </div>
                </fieldset>
                {!displayed.length && <p>No transactions from this source.</p>}
                {displayed.length > visible && <button type="button" className={s.transactionMore}
                    onClick={() => show(count => count + transactionBatch)}>Show {Math.min(transactionBatch, displayed.length - visible)} more</button>}
            </>}
            {!data.orders.length && data.state === "ok" && <p>No Hub orders match these details.</p>}
            {data.truncated && <p>Hub returned only recent results. Search an older order or invoice by number.</p>}
        </>}
        {linkError && <p role="alert">{linkError}</p>}
        <div className={s.transactionActions}>
            <button type="button" disabled={saving} onClick={cancel}>{backLabel}</button>
            {chosen && !changed && !query.isError && <button type="button" data-primary disabled={saving || loading} onClick={submit}>
                {saving ? "Saving…" : chosen.match === "receipt" ? "Save receipt" : "Link order for review"}
            </button>}
        </div>
    </section>;
}

function UnlinkReportPanel({claim, previous, linkVersion, refresh, close}: {
    claim: string; previous?: number; linkVersion?: string | null; refresh: () => void; close: () => void;
}) {
    const [saving, save] = useState(false);
    const [failed, fail] = useState(false);
    return <div className={s.linkPanel}>
        <p>Remove this report’s link? The Hub order stays unchanged.</p>
        {failed && <p role="alert">Couldn’t remove the link. Refresh and check the order before retrying.</p>}
        <button type="button" disabled={saving} className={s.linkButton} onClick={async () => {
            save(true);
            fail(false);
            try {
                await conversationsApi.linkPayment(claim, null, previous, undefined, linkVersion);
                close();
                refresh();
            } catch {
                fail(true);
            } finally {
                save(false);
            }
        }}>{saving ? "Saving…" : "Confirm unlink"}</button>
        <button type="button" disabled={saving} onClick={close}>Cancel</button>
    </div>;
}

function OrderLink({claim, previous, linkVersion, refresh, allowRelink = false, receiptNeeded = false}: {
    claim: string; previous?: number; linkVersion?: string | null; refresh: () => void; allowRelink?: boolean; receiptNeeded?: boolean;
}) {
    const [editing, edit] = useState(false);
    const trigger = useRef<HTMLButtonElement>(null);
    const unlink = !!previous && !allowRelink;
    const Icon = unlink ? Unlink : Link2;
    const close = () => {
        edit(false);
        requestAnimationFrame(() => trigger.current?.focus());
    };
    if (!editing) return <button type="button" ref={trigger} className={s.linkButton} onClick={() => edit(true)}>
        <Icon size={14}/>{unlink ? "Unlink report" : receiptNeeded ? "Match receipt" : "Find transaction"}
    </button>;
    return unlink
        ? <UnlinkReportPanel claim={claim} previous={previous} linkVersion={linkVersion} refresh={refresh} close={close}/>
        : <TransactionPicker claim={claim} previous={previous} linkVersion={linkVersion} cancel={close} refresh={refresh}/>;
}

function stamp(at: string) {
    return Number.isFinite(Date.parse(at)) ? deskTime.format(new Date(at)) + " EAT" : "Time unavailable";
}

function amount(currency?: string, value?: string) {
    if (!currency || !value) return "Amount unavailable";
    // Group digits without converting the exact Hub decimal to a JS float.
    const [whole, cents] = value.split(".");
    return currency + " " + whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + (cents ? "." + cents : "");
}

type PaymentProps = {
    payments: Payments; queue: PaymentQueue; search: string; changeSearch: (value:string)=>void;
    channel: string; open: (id:string, profile?:boolean)=>void; canManage: boolean;
    inspect?: (row: PaymentEvidence) => void;
    selected?: {id: string; key: string};
    compact?: boolean;
    desktopPayments?: boolean;
    quotations?: {count: number; items: PendingQuotation[]};
    quotationError?: boolean;
    refreshQuotations?: () => void;
    openQuotation?: (id: string) => void;
};

export function paymentMatches(row: PaymentEvidence, channel: string, search: string) {
    const term = search.trim().toLowerCase();
    return (channel === "all" || row.channel === channel) &&
        [row.name, row.order, row.reference, row.quote, ...(row.reports ?? []).map(report => report.quote),
            ...(row.methods ?? []), row.fulfillment, hubStatus(row)].some(value => !term || value?.toLowerCase().includes(term));
}

function PaymentRow({row, open, canManage, refresh, inspect, selected, review}: Pick<PaymentProps,"open"|"canManage"|"inspect"|"selected"> & {
    row: PaymentEvidence; refresh: () => void; review: (view: "history" | "review") => void;
}) {
    const name = row.name || "Customer";
    const ref = row.order || row.reference;
    const paid = !!row.order && !row.review_state;
    const partial = row.review_state === "partial";
    const closed = closedReport(row);
    const ItemIcon = paid ? ReceiptText : ref ? Package : ScanSearch;
    const StatusIcon = paid ? BadgeCheck : ref ? Clock3 : Link2;
    const reported = row.reports?.[0]?.at ?? row.at;
    return <article className={s.hubRow} data-selected={selected && matchesPaymentSelection(row, selected) || undefined} aria-label={name + (ref ? " · " + ref : "")}>
        <div className={s.hubCustomer}>
            <span className={s.photo}><Avatar name={name} customerKey={row.person || row.conversation_id}
                src={row.avatar_url} size={40}/><ChannelIcon channel={row.channel}/></span>
            <div><strong>{name}</strong>
                <div className={s.byline}><Country iso={row.country_iso}/>
                    <time dateTime={reported} title={row.reports?.length || row.claim_id ? "Reported" : paid ? "Confirmed" : "Hub checked"}>
                        <CalendarClock size={13} aria-hidden/>{stamp(reported)}
                    </time>
                </div>
            </div>
        </div>
        <button className={s.profileLink} aria-label={"Profile for " + name} onClick={()=>open(row.conversation_id,true)}>
            <UserRound size={15}/>Profile
        </button>
        <div className={s.hubOrder}>
            <div className={s.hubLine}><ItemIcon size={15} aria-hidden/>
                <div>
                    {ref ? <HubOrderLink row={row}/> : <strong>Which order was paid?</strong>}
                    {row.amount && (!paid || row.confirmed_amount) && <p>Total {amount(row.currency,row.amount)}</p>}
                    {!ref && <p>Find the transaction by phone or receipt.</p>}
                </div>
            </div>
            {row.quote && <div className={s.hubLine}><MessageCircle size={15} aria-hidden/><span>{row.quote}</span></div>}
        </div>
        <div className={s.hubProgress}>
            {(paid || partial) && <div className={s.hubLine}><WalletCards size={15} aria-hidden/>
                <div><strong>{amount(row.currency,partial ? row.confirmed_amount : row.confirmed_amount ?? row.amount)} confirmed</strong>
                    <p>{[row.methods?.join(" + "), partial ? row.confirmed_at && stamp(row.confirmed_at) : stamp(row.at)].filter(Boolean).join(" · ")}</p>
                    {partial && row.balance && <strong>Balance {amount(row.currency,row.balance)}</strong>}
                </div>
            </div>}
            {!partial && !paid && row.balance && <p>Balance {amount(row.currency, row.balance)}</p>}
            <div className={s.hubState}>Hub status
                <span data-state={paid ? "paid" : closed ? "closed" : "pending"}><StatusIcon size={13}/>{hubStatus(row)}</span>
                {row.fulfillment && !closed && <span data-state="shipping"><Truck size={13}/>Fulfillment · {row.fulfillment}</span>}
            </div>
        </div>
        <div className={s.hubActions}>
            {!paid && !closed && <button type="button" data-payment-review onClick={() => inspect ? inspect(row) : review("review")}><WalletCards size={15}/>Review payment</button>}
            {(paid || closed) && <button type="button" data-payment-history onClick={() => inspect ? inspect(row) : review("history")}><History size={15}/>Payment history</button>}
            {!inspect && <button type="button" onClick={() => open(row.conversation_id)}><MessagesSquare size={15}/>Open chat</button>}
        </div>
        {!!row.reports?.length && <details className={s.reports}>
            <summary>Customer {row.reports.length === 1 ? "report" : "reports (" + row.reports.length + ")"}</summary>
            {row.reports.map(report=><div key={report.claim_id}>
                <time dateTime={report.at}>{stamp(report.at)}</time>
                <p>{report.quote}</p>
                <div className={s.hubActions}>
                    <button onClick={()=>open(report.conversation_id)}><MessageCircle size={14}/>Open report chat</button>
                    {canManage && report.linked_by_staff && row.hub_id &&
                        <OrderLink claim={report.claim_id} previous={row.hub_id} linkVersion={report.link_version} refresh={refresh}/>}
                </div>
            </div>)}
        </details>}
    </article>;
}

export function paymentKey(row: PaymentEvidence) {
    return row.claim_id ? "claim:" + row.claim_id : row.hub_id
        ? "order:" + row.hub_id : row.conversation_id + ":" + row.at;
}

export function matchesPaymentSelection(row: PaymentEvidence, selection: {id: string; key: string}) {
    return (row.conversation_id === selection.id && paymentKey(row) === selection.key) ||
        !!row.reports?.some(report => report.conversation_id === selection.id &&
            "claim:" + report.claim_id === selection.key);
}

export function paymentReports(row: PaymentEvidence) {
    return row.reports?.length ? row.reports
        : row.quote ? [{claim_id: row.claim_id, linked_by_staff: row.linked_by_staff, at: row.at, quote: row.quote, conversation_id: row.conversation_id}] : [];
}

export function selectedPaymentReport(row: PaymentEvidence, selection: NonNullable<PaymentProps["selected"]>) {
    return paymentReports(row).find(report => report.conversation_id === selection.id &&
        (!selection.key.startsWith("claim:") || selection.key === "claim:" + report.claim_id));
}

function PaymentOrderProgress({row}: {row: PaymentEvidence}) {
    const progress = row.order_progress;
    if (!progress && !row.hub_checked_at) return null;
    const status = progress?.payment_event_status;
    const receivedAt = progress?.payment_event_received_at;
    const labels = {
        received: "Received by Neema",
        retrying: "Waiting for a retry",
        needs_review: "Needs staff review",
        applied: "Applied in Neema",
        stale: "Older update ignored",
    };
    return <dl className={`${s.reviewFacts} ${s.orderProgress}`} aria-label="Order processing">
        {progress?.checkout_recorded_at && <div><dt>Checkout recorded</dt>
            <dd><time dateTime={progress.checkout_recorded_at}>{stamp(progress.checkout_recorded_at)}</time></dd></div>}
        {status && <div><dt>Hub payment update</dt>
            <dd>{labels[status]}{receivedAt && <time dateTime={receivedAt}>{stamp(receivedAt)}</time>}</dd></div>}
        {progress?.next_retry_at && <div><dt>Next retry</dt>
            <dd><time dateTime={progress.next_retry_at}>{stamp(progress.next_retry_at)}</time></dd></div>}
        {row.hub_checked_at && <div><dt>Last checked in Hub</dt>
            <dd><time dateTime={row.hub_checked_at}>{stamp(row.hub_checked_at)}</time></dd></div>}
    </dl>;
}

export function PaymentHistory({row, open, review = false}: {row: PaymentEvidence; open: (id: string) => void; review?: boolean}) {
    const paid = !!row.order && !row.review_state;
    const paymentEvents = paymentReports(row).map((report, index) => ({
        key: report.claim_id ?? "report:" + index, at: report.at, title: "Payment reported by customer",
        detail: report.quote, chat: report.conversation_id,
    })).sort((a,b) => (Date.parse(b.at) || 0) - (Date.parse(a.at) || 0));

    if (review) {
        return <>
            {(row.order || row.reference) && <HubOrderLink row={row}/>}
            {paymentEvents.slice(0, 10).map(event => <div key={event.key} className={s.pendingHistoryEntry}>
                <span data-payment-tag>Customer report</span>
                <strong>{event.title}</strong>
                {event.detail && <p>{event.detail}</p>}
            </div>)}
            <div className={s.pendingHistoryEntry} data-confirmed={paid || undefined}>
                <span data-payment-tag>Hub verification</span>
                <strong>{paid ? "Payment confirmed in Hub" : hubStatus(row)}</strong>
                {row.confirmed_amount && <p>{amount(row.currency, row.confirmed_amount)} confirmed in Hub</p>}
                {row.confirmed_at && <time dateTime={row.confirmed_at}>{stamp(row.confirmed_at)}</time>}
            </div>
            <PaymentOrderProgress row={row}/>
            <HubTransaction value={row.hub_transaction}/>
        </>;
    }
    return <>
        {(row.order || row.reference) && <HubOrderLink row={row}/>}
        <div className={s.reviewHighlight} data-confirmed={paid || undefined}>
            <strong>{hubStatus(row)}</strong>
            {(row.confirmed_amount || (paid && row.amount)) && <span>{amount(row.currency, row.confirmed_amount ?? row.amount)} confirmed in Hub</span>}
            {row.balance && <span>Balance {amount(row.currency, row.balance)}</span>}
            {(row.confirmed_at || paid && row.at) && <span>{stamp(row.confirmed_at ?? row.at)}</span>}
        </div>
        <PaymentOrderProgress row={row}/>
        <HubTransaction value={row.hub_transaction}/>
        {paymentEvents.length > 0 ? <ul className={s.reviewLines} aria-label="Payment events, newest first">
            {paymentEvents.map(event => <li key={event.key}>
                <div><strong>{event.title}</strong>{event.at && <time dateTime={event.at}>{stamp(event.at)}</time>}
                    {event.detail && <p>{event.detail}</p>}</div>
                {event.chat && <button type="button" onClick={() => open(event.chat!)}>Open report chat</button>}
            </li>)}
        </ul> : <p>No payment events available for this order.</p>}
    </>;
}

function LinkPaidReport({report, order, refresh}: {
    report: PaymentEvidence; order: PaymentEvidence; refresh: () => void;
}) {
    const [code, setCode] = useState("");
    return <>
        <p>Link a verified receipt to {order.order}.</p>
        <SaveReceiptCode row={{...report, reference: order.order, hub_id: order.hub_id}}
            code={code} change={setCode} refresh={refresh}/>
    </>;
}

export function PaymentHistoryCard({selected, evidence, partial, open, currentReport, canManage, refresh}: {
    selected: PaymentEvidence;
    evidence: PaymentEvidence[];
    partial: boolean;
    open: (id: string) => void;
    currentReport?: ReturnType<typeof selectedPaymentReport>;
    canManage: boolean;
    refresh: () => void;
}) {
    const key = paymentKey(selected);
    const pending = !closedReport(selected) && (!selected.order || !!selected.review_state);
    const reports = paymentReports(selected);
    const activeReport = currentReport ?? reports[0];
    const earlierReports = pending && activeReport ? reports.filter(report =>
        report.claim_id !== activeReport.claim_id || report.at !== activeReport.at) : [];
    const recent = [...new Map(evidence.map(row => [paymentKey(row), row])).values()]
        .filter(row => paymentKey(row) !== key)
        .sort((a, b) => (Date.parse(b.confirmed_at || b.at) || 0) - (Date.parse(a.confirmed_at || a.at) || 0));
    return <section className={s.workspaceCard} aria-label="Payment history">
        <h2>Payment history</h2>
        {partial && <p role="status">Partial history. Check older Hub orders from the queue.</p>}
        {!pending && <PaymentHistory row={selected} open={open} review/>}
        {earlierReports.map(report => <details key={report.claim_id ?? report.at} className={s.historyDetails}>
            <summary><span><strong>Customer report</strong><small>{stamp(report.at)}</small></span></summary>
            <p>{report.quote}</p>
            <button type="button" className={s.workspaceContextLink} onClick={() => open(report.conversation_id)}>Open report chat</button>
        </details>)}
        {pending && !recent.length && !earlierReports.length && <p>No other payment records in this view.</p>}
        {recent.slice(0, 9).map(row => <details key={paymentKey(row)} className={s.historyDetails}>
            <summary>
                <span><strong>{row.order || row.reference || "Payment report"}</strong>
                    <small>{stamp(row.confirmed_at || row.at)}</small></span>
                <span data-payment-tag>{hubStatus(row)}</span>
            </summary>
            <PaymentHistory row={row} open={open}/>
            {canManage && selected.order && selected.hub_id && !selected.review_state &&
                row.claim_id && !row.hub_id && row.person === selected.person &&
                row.suggestions?.some(order => order.id === selected.hub_id && order.number === selected.order) &&
                <LinkPaidReport report={row} order={selected} refresh={refresh}/>}
        </details>)}
        {recent.length > 9 && <p>Showing 10 of {recent.length + 1} available payment records.</p>}
    </section>;
}

export function PaidReceipt({row, canManage, linkedClaim, refresh}: {
    row: PaymentEvidence; canManage: boolean; linkedClaim?: string; refresh: () => void;
}) {
    const href = hubOrderHref(row);
    return <section className={s.workspaceCard} aria-label="Selected paid payment" data-payment-card>
        <span className={s.paidStatus}><BadgeCheck size={14} aria-hidden/> Paid</span>
        <h2>Payment confirmed in Hub</h2>
        <dl className={s.pendingFacts}>
            <div><dt>Order</dt><dd><HubOrderLink row={row}/></dd></div>
            <div><dt>{row.confirmed_amount ? "Confirmed amount" : "Order total"}</dt>
                <dd>{amount(row.currency, row.confirmed_amount ?? row.amount)}</dd></div>
            {row.confirmed_at && <div><dt>Confirmed</dt><dd><time dateTime={row.confirmed_at}>{stamp(row.confirmed_at)}</time></dd></div>}
            {!!row.methods?.length && <div><dt>Method</dt><dd>{row.methods.join(" + ")}</dd></div>}
            {row.fulfillment && <div><dt>Fulfillment</dt><dd>{row.fulfillment}</dd></div>}
        </dl>
        <HubTransaction value={row.hub_transaction}/>
        {(href || canManage && linkedClaim && row.hub_id) &&
            <div className={s.paymentSheetActions}>
                {href && <a className={s.paymentVerify} href={href} target="_blank" rel="noopener noreferrer">Open order in Hub</a>}
                {canManage && linkedClaim && row.hub_id &&
                    <OrderLink key={linkedClaim} claim={linkedClaim} previous={row.hub_id} refresh={refresh}/>}
            </div>}
    </section>;
}

export function PaymentReview({row, initial = "review", inline, open, close, canManage, refresh, selectedReport, openReportMessage, history}: {
    row: PaymentEvidence; initial?: "review" | "history"; inline?: boolean; open: (id: string) => void;
    close: () => void; canManage: boolean; refresh: () => void;
    selectedReport?: ReturnType<typeof selectedPaymentReport>; openReportMessage?: () => void;
    history?: {evidence: PaymentEvidence[]; partial: boolean};
}) {
    const [view, setView] = useState<"history" | "review" | "search" | "checks" | "unlink">(initial);
    const [receipt, setReceipt] = useState("");
    const [lookup, setLookup] = useState<PaymentTransactionFilters>({reference: "", receipt: ""});
    const findButton = useRef<HTMLButtonElement>(null);
    const unlinkButton = useRef<HTMLButtonElement>(null);
    const paid = !!row.order && !row.review_state;
    const closed = closedReport(row);
    const sheet = paid || closed ? "history" : view;
    const ref = row.order || row.reference;
    const orderHref = hubOrderHref(row);
    const claimId = canManage ? row.claim_id : undefined;
    const receiptLinked = !!row.linked_by_staff && !!row.hub_transaction;
    const report = selectedReport ?? paymentReports(row)[0];
    const linkedOrder = row.linked_by_staff ? row.hub_id : undefined;
    const hasChecks = !!(row.order_progress || row.hub_checked_at || row.hub_transaction);
    const subtitle = [row.name || "Customer", CHANNEL_CONFIG[row.channel as Channel]?.label].filter(Boolean).join(" · ");
    const title = sheet === "history" ? "Payment history" : "Review payment";
    const openReport = (id: string) => { close(); open(id); };
    const backFromSearch = () => {
        setView("review");
        requestAnimationFrame(() => findButton.current?.focus());
    };
    const findOrder = (reference?: string) => {
        const orderReference = reference || knownOrderReference(receipt, row.hub_id ? row.reference : undefined);
        setLookup({reference: orderReference || "", receipt: orderReference ? "" : receipt.trim()});
        setView("search");
    };
    const reportSummary = sheet !== "history" && report?.quote && <section className={s.customerPaymentReport} aria-label="Customer report">
        <header><h2>Customer report</h2><time dateTime={report.at}>{stamp(report.at)}</time></header>
        <blockquote>{report.quote}</blockquote>
        {!inline || openReportMessage ? <button type="button" className={s.workspaceContextLink}
            onClick={openReportMessage ?? (() => openReport(report.conversation_id))}>Open report chat</button> : null}
    </section>;
    const content = sheet === "history" ? <>
        <PaymentHistory row={row} open={openReport}/>
        <div className={s.paymentReviewActions}>
            {!paid && !closed && <button type="button" onClick={() => setView("review")}>Back to payment review</button>}
            {!inline && (paid || closed) && <button type="button" onClick={close}>Done</button>}
        </div>
    </> : <div className={s.paymentReviewBody}>
        {sheet !== "search" && (ref || row.amount != null) && <dl className={s.reviewFacts}>
            {ref && <div><dt>Order</dt><dd>{orderHref && !claimId ? <HubOrderLink row={row}/> : ref}</dd></div>}
            {row.amount != null && <div><dt>Order total</dt><dd>{amount(row.currency, row.amount)}</dd></div>}
        </dl>}
        {sheet !== "search" && (!(receiptLinked && row.review_state === "awaiting") || Number(row.balance) > 0) && <div className={s.reviewHighlight}>
            <strong>{hubStatus(row)}</strong>
            {row.confirmed_amount && <span>{amount(row.currency, row.confirmed_amount)} confirmed in Hub</span>}
            {row.balance && <span>Balance {amount(row.currency, row.balance)}</span>}
            {row.confirmed_at && <span>{stamp(row.confirmed_at)}</span>}
        </div>}
        {sheet !== "search" && claimId && <>
            {receiptLinked ? <p className={s.linkedReceipt}><BadgeCheck size={15} aria-hidden/> Receipt linked</p>
                : <SaveReceiptCode key={claimId} row={row} code={receipt} change={setReceipt} refresh={refresh} findOrder={findOrder}/>}
        </>}
        {(claimId || orderHref || hasChecks) && <div className={s.paymentToolbar} role="group" aria-label="Payment actions">
            {claimId && <button type="button" ref={findButton} aria-label="Find Hub transaction"
                aria-expanded={sheet === "search"} onClick={() => sheet === "search" ? backFromSearch() : findOrder()}>
                <Search size={14} aria-hidden/> Find Hub
            </button>}
            {orderHref && <a aria-label="Open order in Hub" href={orderHref} target="_blank" rel="noopener noreferrer">
                <ArrowUpRight size={14} aria-hidden/> Open Hub
            </a>}
            {hasChecks && <button type="button" aria-label="Payment checks" aria-expanded={sheet === "checks"}
                onClick={() => setView(sheet === "checks" ? "review" : "checks")}>
                <BadgeCheck size={14} aria-hidden/> Checks
            </button>}
            {claimId && (linkedOrder ? <button type="button" ref={unlinkButton} aria-label="Unlink report" aria-expanded={sheet === "unlink"}
                onClick={() => setView(sheet === "unlink" ? "review" : "unlink")}>
                <Unlink size={14} aria-hidden/> Unlink
            </button> : row.hub_id && ref && <button type="button" onClick={() => findOrder(ref)}>
                <Link2 size={14} aria-hidden/> Link report
            </button>)}
        </div>}
        {sheet === "search" && claimId && <TransactionPicker key={JSON.stringify(lookup)} claim={claimId}
            previous={linkedOrder} linkVersion={row.link_version} reference={lookup.reference}
            knownReference={row.hub_id ? row.reference : undefined}
            receipt={lookup.receipt} backLabel={receiptLinked ? "Back to review" : "Back to receipt"} cancel={backFromSearch}
            refresh={() => { setReceipt(""); refresh(); }}/>}
        {sheet === "checks" && hasChecks && <section className={s.paymentChecks} aria-label="Hub payment checks">
                <PaymentOrderProgress row={row}/>
                <HubTransaction value={row.hub_transaction}/>
        </section>}
        {sheet === "unlink" && claimId && linkedOrder && <UnlinkReportPanel claim={claimId} previous={linkedOrder}
            linkVersion={row.link_version} refresh={refresh} close={() => {
                setView("review");
                requestAnimationFrame(() => unlinkButton.current?.focus());
            }}/>}
        {sheet === "review" && !inline && !history && <div className={s.paymentReviewLinks}>
            <button type="button" onClick={() => setView("history")}>Payment history</button>
            {!report?.quote && <button type="button" onClick={() => openReport(row.conversation_id)}>Open chat</button>}
        </div>}
    </div>;

    return inline ? <>{reportSummary}<section className={s.workspaceCard} aria-label="Selected payment review" data-payment-card>
        <h2>{title}</h2>{content}
    </section></> : <InboxReviewSheet title={title} subtitle={subtitle} close={close}>{reportSummary}{content}
        {history && sheet !== "history" && <PaymentHistoryCard selected={row} currentReport={report} open={openReport}
            canManage={canManage} refresh={refresh} {...history}/>}
    </InboxReviewSheet>;
}

export function paymentOrder(sort: string) {
    return (a: PaymentEvidence, b: PaymentEvidence) =>
        (sort === "Dispatch first" ? dispatchPriority(a) - dispatchPriority(b) : 0)
        || (sort === "Oldest first" ? -1 : 1) * (Date.parse(b.at) - Date.parse(a.at));
}

export function PaymentList({payments, queue, search, changeSearch, channel, open, canManage,
    inspect, selected, compact, desktopPayments, quotations, quotationError, refreshQuotations, openQuotation}: PaymentProps) {
    const hubQuotations = (process.env.NEXT_PUBLIC_HUB_URL ?? "https://hub.bethanyhouse.co.ke").replace(/\/$/, "") + "/admin/sales/quotations";
    const term = search.trim().toLowerCase();
    const quoteRows = queue === "pending" ? (quotations?.items ?? []).filter(quote =>
        (channel === "all" || quote.channel === channel) &&
        (!term || quote.name.toLowerCase().includes(term) || quote.request.toLowerCase().includes(term))) : [];
    const [completing, setCompleting] = useState<string>();
    const [completionError, setCompletionError] = useState<string>();
    async function completeQuotation(id: string) {
        setCompleting(id);
        setCompletionError(undefined);
        try {
            await conversationsApi.completeQuotationReview(id);
            refreshQuotations?.();
        } catch {
            setCompletionError(id);
        } finally {
            setCompleting(undefined);
        }
    }
    const paid = queue === "paid";
    const queueName = paid ? "Paid" : queue === "confirm" ? "Confirm" : "Pending";
    const [sort, setSort] = useState(paid ? "Dispatch first" : "Newest first");
    const [reviewed, setReviewed] = useState<{id: string; key: string; initial: "history" | "review"}>();
    const reviewRow = reviewed && [...payments.pending, ...payments.paid, ...payments.closed]
        .find(row => matchesPaymentSelection(row, reviewed));
    const matches = (row: PaymentEvidence) => paymentMatches(row, channel, search);
    const rows = paymentQueueRows(payments, queue).filter(matches)
        .sort(paymentOrder(sort));
    const closed = payments.closed.filter(matches).sort((a,b)=>Date.parse(b.at)-Date.parse(a.at));
    const checking = payments.loading || payments.refreshing;
    const partial = payments.incomplete || payments.more;
    const queueDescription = paid ? "Open paid orders" : queue === "confirm" ? "Payments to confirm" : "Payment reports";
    const emptyTitle = paid ? "No open paid orders" : queue === "confirm" ? "No payments to confirm" : "No payment reports";
    const emptyMessage = term || channel !== "all" ? "No matches in this view" : emptyTitle + (partial ? " found yet" : "");
    const renderRow = (row: PaymentEvidence) => {
        const key = paymentKey(row);
        if (desktopPayments && inspect) {
            const name = row.name || "Customer";
            const current = selected && matchesPaymentSelection(row, selected);
            const quote = current ? selectedPaymentReport(row, selected)?.quote : row.quote;
            return <button key={key} type="button" className={s.paymentDeskRow}
                aria-label={`${paid ? "Payment history" : "Review payment"} for ${name}${row.order ? ` · ${row.order}` : ""}`}
                aria-current={current ? "true" : undefined} onClick={() => inspect(row)}>
                <ChannelIcon channel={row.channel}/>
                <span><strong>{name}</strong><b>{hubStatus(row)}</b>
                    {quote && <span className={s.pendingQuote}>{quote}</span>}
                    {paid && row.fulfillment && <span className={s.pendingQuote}>Fulfillment · {row.fulfillment}</span>}
                </span>
            </button>;
        }
        return <PaymentRow key={key} row={row} open={open} canManage={canManage}
            inspect={inspect} selected={selected} refresh={payments.refresh}
            review={initial => setReviewed({id: row.conversation_id, key, initial})}/>;
    };
    return <div className={s.payments} data-paid={paid} data-compact={compact || undefined}
        data-payment-list={desktopPayments || undefined}>
        {!compact && <header className={s.paymentQueueHeading}>
            <div><h2>{queueName} queue</h2>
                <span>{CHANNEL_CONFIG[channel as Channel]?.label ?? "All channels"}</span></div>
            <p>{paid ? "Verified payments with orders still open in Hub." : queue === "confirm" ? "Matched payments that need Hub approval or clearing." : "Urgent quotations and payment reports that need review."}</p>
        </header>}
        {queue === "pending" && quotationError && <div role="status" className={s.warning}>
            <span>Couldn’t load quotation requests.</span>
            <button type="button" onClick={refreshQuotations}>Retry</button>
        </div>}
        {quoteRows.length > 0 && <section className={s.quotationQueue} aria-label="Urgent quotation requests">
            <h3>Urgent quotation requests</h3>
            {(quotations?.count ?? 0) > (quotations?.items.length ?? 0) && <p>Showing the oldest 100 requests.</p>}
            {quoteRows.map(quote => <article className={s.quotationRequest} key={quote.id}>
                <div><strong>{quote.name}</strong>
                    <time dateTime={quote.requested_at}>{orderDate.format(new Date(quote.requested_at))}</time>
                </div>
                <b className={s.quotationReason}>{quote.reason}</b>
                <p>{quote.request}</p>
                <footer>
                    <button type="button" onClick={() => openQuotation?.(quote.conversation_id)}>Open chat</button>
                    <a href={quote.hub_quotation_id ? hubQuotations + "?quotation_id=" + quote.hub_quotation_id : hubQuotations}
                        target="_blank" rel="noreferrer">
                        {quote.hub_quotation_id ? "Open Hub quotation" : "Hub quotations"} <ArrowUpRight size={13}/>
                    </a>
                    {canManage && <button type="button" disabled={!!completing}
                        onClick={() => void completeQuotation(quote.id)}>
                        {completing === quote.id ? "Completing…" : "Mark reviewed"}
                    </button>}
                </footer>
                {completionError === quote.id && <p role="alert">Couldn’t complete this request. Try again.</p>}
            </article>)}
        </section>}
        <div className={s.sort}>
            <span aria-live="polite" className={s.queueStatus}>
                <strong>{queueDescription}{payments.ready && " · " + rows.length}</strong>
                {(payments.error || checking || partial) && <span>
                    {checking ? "Checking Hub…" : payments.error ? "Unavailable" : "Partial list"}
                </span>}
            </span>
            <button onClick={()=>setSort(sort === "Dispatch first" ? "Newest first" : sort === "Newest first" ? "Oldest first" : paid ? "Dispatch first" : "Newest first")}>
                <ArrowDownWideNarrow size={15}/>{sort}
            </button>
            {!compact && <InboxSearch payments value={search} change={changeSearch}/>}
        </div>
        {(payments.more || (!checking && (payments.incomplete || payments.error))) &&
            <div role="status" className={s.warning}>
                {!checking && (payments.incomplete || payments.error) && <>
                    <span>{payments.error ? "Couldn’t load payment records." : payments.unchecked
                        ? payments.unchecked + (payments.unchecked === 1 ? " Hub order still to check" : " Hub orders still to check")
                        : "Some orders couldn’t be verified."}</span>
                    <button onClick={payments.refresh}>{payments.unchecked ? "Refresh" : "Retry"}</button>
                </>}
                {payments.more && <button disabled={checking} onClick={payments.moreOrders}><History size={14} aria-hidden/>Check older Hub orders</button>}
            </div>}
        {!rows.length && !payments.error && (desktopPayments || (!partial && !checking)) &&
            <div className={desktopPayments ? s.paymentQueueEmpty : s.empty} role="status">
                {desktopPayments && <ReceiptText size={20} aria-hidden/>}
                <strong>{checking ? "Checking payment records…" : emptyMessage}</strong>
                {desktopPayments && !checking && (term || channel !== "all") && <p>Try another channel or search term.</p>}
            </div>}
        {rows.map(renderRow)}
        {reviewed && reviewRow && <PaymentReview key={reviewed.key} row={reviewRow} initial={reviewed.initial}
            history={reviewed.initial === "review" ? {
                evidence: threadEvidence(payments, reviewRow.conversation_id, reviewRow.person),
                partial: payments.incomplete || payments.more,
            } : undefined}
            open={open} close={() => setReviewed(undefined)} canManage={canManage} refresh={payments.refresh}/>}
        {queue === "pending" && closed.length > 0 && <details className={s.closed}>
            <summary>Cancelled and refunded reports ({closed.length})</summary>
            {closed.map(renderRow)}
        </details>}
    </div>;
}
