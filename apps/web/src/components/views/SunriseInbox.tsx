import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { CalendarClock, History, Link2, Unlink, MessageCircle, Package, WalletCards, ReceiptText, ScanSearch, Truck, UserRoundCheck, ArrowDownWideNarrow, BadgeCheck, WifiOff, RefreshCw, Clock3, Hand, LockKeyhole, UserRound, LayoutGrid, MessagesSquare, Search, Wallet, X } from "lucide-react";
import type { ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Avatar } from "@/components/ui/Avatar";
import { conversationsApi, type CustomerGlance, type InboxSummary, type PaymentEvidence,
    type PaymentTransaction, type PaymentTransactionFilters, type PaymentTransactionResults } from "@/lib/api";
import { CHANNEL_CONFIG } from "@/lib/channels";
import { countryFlag, countryName, displayName, formatPhone } from "@/lib/utils";
import type { Inbox } from "@/hooks/useInbox";
import type { Channel, Conversation } from "@/types";
import { chatNumber, handlingLabel } from "@/lib/customerFacts";
import { splitEvidence, closedReport, hubStatus, dispatchPriority, hubOrderHref, hubRecordHref } from "@/lib/inboxEvidence";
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

export function PurchaseHistorySheet({id, agentId, subtitle, close}: {
    id: string; agentId?: string; subtitle: string; close: () => void;
}) {
    const history = usePurchaseHistory(id, agentId);
    return <InboxReviewSheet title="Purchase history" subtitle={subtitle} close={close}>
        <PurchaseHistory history={history}/>
        <div className={s.paymentSheetActions} data-footer><button type="button" onClick={close}>Done</button></div>
    </InboxReviewSheet>;
}

const orderDate = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Africa/Nairobi", day: "numeric", month: "short", year: "numeric",
});

export function usePurchaseHistory(id?: string, agentId?: string) {
    return useQuery({
        queryKey: ["inbox-purchases", agentId, id],
        enabled: !!id,
        queryFn: () => conversationsApi.glance(id!, true),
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
            <div><span>Total paid · {group.currency}</span>
                <strong>{purchaseAmount(group.currency, group.amount)}</strong>
            </div>
            <span data-payment-tag>{group.orders} paid {group.orders === 1 ? "order" : "orders"}</span>
        </div>)}
        <div className={s.purchaseColumns}><span>Order / date</span><span>Paid amount</span></div>
        <ul className={s.reviewLines}>{purchases.map((order, index) => {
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
    </>;
}

const tabs = [
    ["all", "Chats", "Chats", "All chats, everyone", MessagesSquare],
    ["yours", "Me", "Assigned to me", "Chats assigned to you", UserRoundCheck],
    ["returning", "Repeat", "Repeat customers", "Previous Hub buyers · read and unread chats", UserRoundCheck],
    ["attention", "Action", "Action needed", "Unread chats that need you and follow-ups due", Hand],
    ["pending", "Pending", "Pending payment confirmation", "Customer reported payment · awaiting Hub confirmation", Wallet],
    ["paid", "Paid", "Paid", "Payments confirmed in Hub", BadgeCheck],
    ["confirm", "Confirm", "Confirm contacts", "Contacts awaiting verification in Hub", UserRoundCheck],
] as const;
export type Queue = typeof tabs[number][0];
export type Owner = "all" | "yours" | "team" | "waiting";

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

export function CustomerFacts({ conversation, agent, handler = conversation, locked, full, hideCountry, hideFlag, hideHandler }: {
    conversation: Conversation; agent?: string; handler?: Conversation; locked?: boolean; full?: boolean;
    hideCountry?: boolean; hideFlag?: boolean; hideHandler?: boolean;
}) {
    // The CRM starts unstaged leads at New. Pickup is channel-specific.
    const stage = conversation.lead_stage?.trim() || "new";
    return <span className={s.facts}>
        {!hideCountry && <Country iso={conversation.country_iso} fallback={conversation.country} hideFlag={hideFlag}/>}
        <span className={s.stage} data-stage={stage} title={`Lead stage: ${stage}`}>
            {stage.replace(/_/g, " ")}
        </span>
        {!hideHandler && <Handler conversation={conversation} agent={agent} handler={handler} locked={locked} full={full}/>}
    </span>;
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
            {compact && channel}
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
    loading?: boolean;
}

export function usePayments(agent: string | undefined, open: boolean) {
    const [data, set] = useState<PaymentPage>();
    const sequence = useRef(0);
    const busy = useRef(false);
    const read = useCallback(async (previous?: PaymentPage) => {
        if (!agent) return;
        const request = ++sequence.current;
        busy.current = true;
        set(old => old && {...old, loading:true});
        try {
            const page = await conversationsApi.paymentReview(open, previous?.before ?? undefined);
            if (request !== sequence.current) return;
            set({agent, items:[...(previous?.items ?? []), ...page.items], before:page.before,
                unchecked:page.unchecked, incomplete:page.incomplete || !!previous?.incomplete});
        } catch {
            // Do not display a stale approval after a failure or an access change.
            if (request === sequence.current) set({agent, items:[], before:null, incomplete:true, error:true});
        } finally {
            if (request === sequence.current) busy.current = false;
        }
    }, [agent, open]);

    useEffect(() => {
        if (!agent) { set(undefined); return; }
        void read();
        // Never crawl the entire Hub on a poll. Older pages are staff initiated.
        const refresh = () => {
            if (!document.hidden && !busy.current) void read();
        };
        const timer = window.setInterval(refresh, open ? 30000 : 180000);
        document.addEventListener("visibilitychange", refresh);
        window.addEventListener("online", refresh);
        return () => {
            sequence.current++;
            window.clearInterval(timer);
            document.removeEventListener("visibilitychange", refresh);
            window.removeEventListener("online", refresh);
        };
    }, [agent, read]);

    const current = data?.agent === agent ? data : undefined;
    const lists = useMemo(() => splitEvidence((current?.items ?? []).filter(r => r.order || r.quote?.trim())), [current]);
    const closed = useMemo(() => (current?.items ?? []).filter(closedReport), [current]);
    return {...lists, closed, incomplete: current?.incomplete ?? true, loading: !current || current.loading,
        unchecked:current?.unchecked, error: current?.error, more: !!current?.before,
        moreOrders: () => { if (current?.before && !current.loading) void read(current); },
        refresh: () => void read()};
}

export function PhoneInboxIcon({ name }: {name: string}) {
    return <i aria-hidden="true" className={s.phoneIcon}
        style={{maskImage: `url(/inbox/phone/${name}.svg)`}}/>;
}

const phoneQueueIcons = {all: "chats", yours: "me", returning: "repeat", attention: "hand", pending: "wallet", paid: "paid", confirm: "repeat"};

type Payments = ReturnType<typeof usePayments>;
export function SunriseTabs({queue, choose, payments, allowed, summary, thread = false, phone = false, scope, contacts}: {
    queue: Queue; choose:(q:Queue)=>void; payments: Payments; allowed:boolean; summary: InboxSummary|null; thread?:boolean; phone?: boolean; scope?: string; contacts?: {count: number; more: boolean};
}) {
    const count = (rows: PaymentEvidence[]) => new Set(rows.map(r => r.person)).size;
    const counts = {all: summary?.total, yours: summary?.owners?.yours ?? summary?.yours, returning: summary?.returning, attention: summary?.attention,
        pending: payments.error || payments.loading || payments.more || payments.incomplete ? undefined : count(payments.pending),
        paid: payments.incomplete || payments.loading ? undefined : count(payments.paid), confirm: contacts?.count};
    return <div className={thread ? s.compact : s.mast} data-phone-queues={phone}>
        {!thread && <div className={s.heading}>
            <h1>{queue === "confirm" ? "Inbox" : scope ? tabs.find(([key]) => key === queue)?.[1] ?? "Inbox" : queue === "pending" || queue === "paid" ? "Payment review" : "Inbox"}</h1>
            {scope && queue !== "confirm" ? <span>{scope}</span> : summary && <span title="Human-held conversations across all channels">{summary.human} live</span>}
        </div>}
        <nav className={s.tabs} aria-label="Inbox views">
            {tabs.map(([key,short,label,hint,Icon]) => {
                if (!allowed && (key === "returning" || key === "paid" || key === "pending")) return null;
                if (key === "confirm" && !contacts) return null;
                const n = counts[key];
                const display = n == null ? "–" : n > 999 ? "999+" : (key === "paid" && payments.more || key === "confirm" && contacts?.more) ? n + "+" : n;
                return <button key={key} data-view={key} aria-pressed={key===queue} onClick={()=>choose(key)}
                    title={hint}
                    aria-label={label + (n == null ? ", count unavailable" : ", " + display)}>
                    <span className={s.queueCount}><span className={s.queueIcon}>{phone ? <PhoneInboxIcon name={phoneQueueIcons[key]}/> : <Icon aria-hidden="true"/>}</span>{display}</span>
                    {short}
                </button>;
            })}
        </nav>
    </div>;
}

const handlers = [
    ["ai","Neema","Handled by Neema"],
    ["yours","Me","Assigned to me"],
    ["team","Team","Assigned to another staff member"],
    ["waiting","Wait","In human mode, awaiting assignment"],
] as const;

export function OwnerFilters({value, onChange}: {
    value: Owner | "ai"; onChange:(v:Owner | "ai")=>void;
}) {
    return <div role="group" aria-label="Handling the conversation" className={s.owner}>
        {handlers.map(([key,label,hint])=>
            <button key={key} data-handler={key} aria-pressed={value===key} onClick={()=>onChange(value===key ? "all" : key)}
                aria-label={label + " · " + hint} title={hint}>
                {label}
            </button>)}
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
    receipt_matched: "One transaction matches the phone and receipt. Hub still checks payment approval.",
    reference_conflict: "The order or invoice number points to a different transaction. Check both numbers.",
    receipt_conflict: "This receipt appears on multiple transactions. Resolve the duplicate in Hub before linking.",
    receipt_unmatched: "No usable receipt matches this customer. Check the code or open the transaction in Hub.",
    receipt_unavailable: "Neema couldn’t verify this receipt. Check the printed receipt or transaction in Hub.",
};
const blankTransactionSearch = {reference: "", receipt: ""};
const transactionBatch = 6;

function SaveReceiptCode({row, refresh}: {row: PaymentEvidence; refresh: () => void}) {
    const [code, setCode] = useState("");
    const [saving, setSaving] = useState(false);
    const [feedback, setFeedback] = useState("");
    return <form className={s.receiptSave} aria-label="Save Hub transaction code" onSubmit={async event => {
        event.preventDefault();
        if (!row.claim_id || !code.trim() || saving) return;
        setSaving(true);
        setFeedback("");
        try {
            await conversationsApi.linkPayment(row.claim_id, null, row.linked_by_staff ? row.hub_id : undefined,
                {reference: "", receipt: code.trim()}, row.link_version);
            setCode("");
            setFeedback("Transaction saved.");
            refresh();
        } catch {
            setFeedback("Couldn’t save this code. Search Hub to check for a matching transaction.");
        } finally {
            setSaving(false);
        }
    }}>
        <label>Receipt or transaction code
            <input type="text" value={code} maxLength={64} autoComplete="off" disabled={saving}
                onChange={event => { setCode(event.currentTarget.value); setFeedback(""); }}/>
        </label>
        <button type="submit" disabled={!code.trim() || saving}>{saving ? "Saving…" : "Save transaction code"}</button>
        {feedback && <p role="status">{feedback}</p>}
    </form>;
}

function HubTransaction({value}: {value?: PaymentEvidence["hub_transaction"]}) {
    const labels = [value?.status, value?.approval].flatMap(item => item ? [item.replaceAll("_", " ")] : []);
    return labels.length > 0 ? <p className={s.transactionStatus}>Hub transaction · {labels.join(" · ")}</p> : null;
}

function TransactionPicker({claim, previous, linkVersion, cancel, refresh}: {
    claim: string; previous?: number; linkVersion?: string | null; cancel: () => void; refresh: () => void;
}) {
    const [form, editForm] = useState<PaymentTransactionFilters>(blankTransactionSearch);
    const [filters, search] = useState<PaymentTransactionFilters>(blankTransactionSearch);
    const [filtersSource, filter] = useState<PaymentSource>("all");
    const [visible, show] = useState(transactionBatch);
    const [selected, select] = useState<number>();
    const [saving, save] = useState(false);
    const [failed, fail] = useState(false);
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
    const displayed = (data?.orders ?? []).filter(row =>
        filtersSource === "all" || filtersSource === "invoice" && !!row.invoice || row.source === filtersSource);
    const chosen = displayed.find(row => row.id === selected && row.selectable);
    const loading = query.isPending || query.isFetching;
    const submit = async () => {
        if (!chosen || saving || changed || query.isError || loading) return;
        save(true);
        fail(false);
        try {
            await conversationsApi.linkPayment(claim, chosen.id, previous, filters, linkVersion);
            cancel();
            refresh();
        } catch {
            fail(true);
            void query.refetch();
        } finally {
            save(false);
        }
    };
    return <section className={s.transactionPicker} aria-label="Find Hub transaction">
        <header ref={heading} tabIndex={-1}>
            <strong><ScanSearch size={16} aria-hidden/> Find Hub transaction</strong>
            <p>A phone match keeps the report Pending until you match a receipt.</p>
        </header>
        <form className={s.transactionSearch} onSubmit={event => {
            event.preventDefault();
            select(undefined); show(transactionBatch); filter("all"); fail(false);
            if (changed) search({reference: form.reference.trim(), receipt: form.receipt.trim()});
            else void query.refetch();
        }}>
            <label>Order or invoice number
                <input type="search" value={form.reference} maxLength={64} autoComplete="off"
                    onChange={e => editForm({...form, reference: e.target.value})} disabled={saving}/>
            </label>
            <label>Receipt or transaction code
                <input type="search" value={form.receipt} maxLength={64} autoComplete="off"
                    onChange={e => editForm({...form, receipt: e.target.value})} disabled={saving}/>
            </label>
            <button type="submit" disabled={saving || loading}><Search size={16} aria-hidden/> Search Hub</button>
        </form>
        {loading ? <p role="status">Checking Hub…</p> : query.isError ?
            <p role="alert">Hub transactions are temporarily unavailable. Try Search Hub again.</p> : data && <>
            <p role="status">{changed ? "Search Hub to apply the new details." : transactionFeedback[data.state]}</p>
            {data.orders.length > 0 && <>
                <div className={s.transactionFilters} role="group" aria-label="Transaction source">
                    {paymentSources.map(([key, label]) => <button key={key} type="button" disabled={saving}
                        aria-pressed={filtersSource === key} onClick={() => { filter(key); show(transactionBatch); select(undefined); }}>
                        {label}</button>)}
                </div>
                <fieldset className={s.transactionList} disabled={saving || changed}>
                    <legend>Choose an order <span>{displayed.length} found</span></legend>
                    <div className={s.transactionRows}>
                    {displayed.slice(0, visible).map(row => <label key={row.id} data-selected={row.id === selected}>
                        <input name={`payment-order-${claim}`} type="radio" disabled={!row.selectable}
                            checked={row.id === selected} onChange={() => select(row.id)}/>
                        <span className={s.transactionIdentity}>
                            <strong>{row.number}</strong>
                            <span>{sourceNames[row.source]}{row.invoice && ` · ${row.invoice}`}</span>
                            {row.at && Number.isFinite(Date.parse(row.at)) && <time dateTime={row.at}>{orderDate.format(new Date(row.at))}</time>}
                            {row.report_reference && <span data-match="report">Order on this report</span>}
                            {row.after_report && <span data-match="later">Order created after this report</span>}
                        </span>
                        <span className={s.transactionDetails}>
                            <strong>{amount(row.currency ?? undefined, row.amount ?? undefined)}</strong>
                            {row.match === "receipt" ? <><span data-match="receipt">Receipt match</span>
                                <HubTransaction value={row.hub_transaction}/></>
                                : !row.selectable && filters.receipt ? <span>Receipt unverified</span>
                                : row.status && <span>{row.status.replaceAll("_", " ")}</span>}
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
        {failed && <p role="alert">The link could not be saved. Check the refreshed results and try again.</p>}
        <div className={s.transactionActions}>
            <button type="button" disabled={saving} onClick={cancel}>Cancel</button>
            <button type="button" data-primary disabled={saving || loading || query.isError || changed || !chosen} onClick={submit}>
                {saving ? "Saving…" : chosen?.match === "receipt" ? "Link matched receipt" : "Link for review"}
            </button>
        </div>
    </section>;
}

function OrderLink({claim, previous, linkVersion, refresh, allowRelink = false, receiptNeeded = false}: {
    claim: string; previous?: number; linkVersion?: string | null; refresh: () => void; allowRelink?: boolean; receiptNeeded?: boolean;
}) {
    const [editing, edit] = useState(false);
    const [saving, save] = useState(false);
    const [failed, fail] = useState(false);
    const trigger = useRef<HTMLButtonElement>(null);
    const unlink = !!previous && !allowRelink;
    const Icon = unlink ? Unlink : Link2;
    const close = () => {
        fail(false);
        edit(false);
        requestAnimationFrame(() => trigger.current?.focus());
    };
    if (!editing) return <button type="button" ref={trigger} className={s.linkButton} onClick={()=>edit(true)}>
        <Icon size={14}/>{unlink ? "Unlink report" : receiptNeeded ? "Match receipt" : "Find transaction"}
    </button>;
    if (!unlink) return <TransactionPicker claim={claim} previous={previous} linkVersion={linkVersion} cancel={close} refresh={refresh}/>;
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
    payments: Payments; paid: boolean; search: string; changeSearch: (value:string)=>void;
    channel: string; open: (id:string, profile?:boolean)=>void; canManage: boolean;
    inspect?: (row: PaymentEvidence) => void;
    selected?: {id: string; key: string};
    compact?: boolean;
    desktopPayments?: boolean;
};

export function paymentMatches(row: PaymentEvidence, channel: string, search: string) {
    const term = search.trim().toLowerCase();
    return (channel === "all" || row.channel === channel) &&
        [row.name, row.order, row.reference, row.quote, ...(row.reports ?? []).map(report => report.quote),
            ...(row.methods ?? []), row.fulfillment, hubStatus(row)].some(value => !term || value?.toLowerCase().includes(term));
}

function PaymentRow({row, open, canManage, refresh, inspect, selected}: Pick<PaymentProps,"open"|"canManage"|"inspect"|"selected"> & {
    row: PaymentEvidence; refresh: () => void;
}) {
    const name = row.name || "Customer";
    const ref = row.order || row.reference;
    const paid = !!row.order && !row.review_state;
    const partial = row.review_state === "partial";
    const closed = closedReport(row);
    const ItemIcon = paid ? ReceiptText : ref ? Package : ScanSearch;
    const StatusIcon = paid ? BadgeCheck : ref ? Clock3 : Link2;
    const reported = row.reports?.[0]?.at ?? row.at;
    const [sheet, setSheet] = useState<"history" | "review">();
    const canLink = canManage && !!row.claim_id && (row.linked_by_staff || !ref);
    return <article className={s.hubRow} data-selected={selected && matchesPaymentSelection(row, selected) || undefined} aria-label={name + (ref ? " · " + ref : "")}>
        <div className={s.hubCustomer}>
            <span className={s.photo}><Avatar name={name} customerKey={row.person || row.conversation_id}
                src={row.avatar_url} size={40}/><ChannelIcon channel={row.channel}/></span>
            <div><strong>{name}</strong>
                <div className={s.byline}><Country iso={row.country_iso}/>
                    <time dateTime={reported} title={row.reports?.length || !paid ? "Reported" : "Confirmed"}>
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
            <div className={s.hubState}>Hub status
                <span data-state={paid ? "paid" : closed ? "closed" : "pending"}><StatusIcon size={13}/>{hubStatus(row)}</span>
                {row.fulfillment && !closed && <span data-state="shipping"><Truck size={13}/>{row.fulfillment}</span>}
            </div>
        </div>
        <div className={s.hubActions}>
            {!paid && !closed && <button type="button" data-payment-review onClick={() => inspect ? inspect(row) : setSheet("review")}><WalletCards size={15}/>Review payment</button>}
            <button type="button" data-payment-history onClick={() => inspect ? inspect(row) : setSheet("history")}><History size={15}/>Payment history</button>
            <button onClick={()=>inspect ? inspect(row) : open(row.conversation_id)}><MessagesSquare size={15}/>Open chat</button>
            {canLink && row.claim_id &&
                <OrderLink key={row.hub_id ?? "new"} claim={row.claim_id} previous={row.linked_by_staff ? row.hub_id : undefined}
                    linkVersion={row.link_version} refresh={refresh}/>}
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
        {sheet && <PaymentReview key={paymentKey(row)} row={row} initial={sheet}
            open={open} close={() => setSheet(undefined)} canManage={canManage} refresh={refresh}/>}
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
    return <dl className={s.reviewFacts} aria-label="Order processing">
        {progress?.checkout_recorded_at && <div><dt>Checkout recorded</dt>
            <dd><time dateTime={progress.checkout_recorded_at}>{stamp(progress.checkout_recorded_at)}</time></dd></div>}
        {status && <div><dt>Hub payment update</dt>
            <dd>{labels[status]}{receivedAt && <> · <time dateTime={receivedAt}>{stamp(receivedAt)}</time></>}</dd></div>}
        {progress?.next_retry_at && <div><dt>Next retry</dt>
            <dd><time dateTime={progress.next_retry_at}>{stamp(progress.next_retry_at)}</time></dd></div>}
        {row.hub_checked_at && <div><dt>Last checked in Hub</dt>
            <dd><time dateTime={row.hub_checked_at}>{stamp(row.hub_checked_at)}</time></dd></div>}
    </dl>;
}

export function PaymentHistory({row, open, review = false}: {row: PaymentEvidence; open: (id: string) => void; review?: boolean}) {
    const paid = !!row.order && !row.review_state;
    const partial = row.review_state === "partial" && !!row.confirmed_amount;
    const paymentEvents = [
        ...paymentReports(row).map((report, index) => ({
            key: report.claim_id ?? "report:" + index, at: report.at, title: "Payment reported by customer",
            detail: report.quote, chat: report.conversation_id, confirmed: false,
        })),
        ...(paid || partial ? [{
            key: "confirmed", at: row.confirmed_at ?? (paid ? row.at : ""),
            title: partial ? "Partial payment confirmed in Hub" : "Payment confirmed in Hub",
            detail: amount(row.currency, row.confirmed_amount ?? row.amount),
            chat: null, confirmed: true,
        }] : []),
    ].sort((a,b) => (Date.parse(b.at) || 0) - (Date.parse(a.at) || 0));

    if (review) {
        return <>
            {(row.order || row.reference) && <HubOrderLink row={row}/>}
            {paymentEvents.filter(event => !event.confirmed).slice(0, 10).map(event => <div key={event.key} className={s.pendingHistoryEntry}>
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
            {row.confirmed_at && <span>{stamp(row.confirmed_at)}</span>}
        </div>
        <PaymentOrderProgress row={row}/>
        <HubTransaction value={row.hub_transaction}/>
        {paymentEvents.length > 0 ? <ul className={s.reviewLines} aria-label="Payment events, newest first">
            {paymentEvents.map(event => <li key={event.key} data-confirmed={event.confirmed || undefined}>
                <div><strong>{event.title}</strong>{event.at && <time dateTime={event.at}>{stamp(event.at)}</time>}
                    {event.detail && <p>{event.detail}</p>}</div>
                {event.chat && <button type="button" onClick={() => open(event.chat!)}>Open report chat</button>}
            </li>)}
        </ul> : <p>No payment events available for this order.</p>}
    </>;
}

export function PaymentHistoryCard({selected, evidence, partial, open}: {
    selected: PaymentEvidence;
    evidence: PaymentEvidence[];
    partial: boolean;
    open: (id: string) => void;
}) {
    const key = paymentKey(selected);
    const recent = [...new Map(evidence.map(row => [paymentKey(row), row])).values()]
        .filter(row => paymentKey(row) !== key)
        .sort((a, b) => (Date.parse(b.confirmed_at || b.at) || 0) - (Date.parse(a.confirmed_at || a.at) || 0));
    return <section className={s.workspaceCard} aria-label="Payment history">
        <h2>Payment history</h2>
        {partial && <p role="status">Partial history. Check older Hub orders from the queue.</p>}
        <PaymentHistory row={selected} open={open} review/>
        {recent.slice(0, 9).map(row => <details key={paymentKey(row)} className={s.historyDetails}>
            <summary>
                <span><strong>{row.order || row.reference || "Payment report"}</strong>
                    <small>{stamp(row.confirmed_at || row.at)}</small></span>
                <span data-payment-tag>{hubStatus(row)}</span>
            </summary>
            <PaymentHistory row={row} open={open}/>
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

export function PaymentReview({row, initial = "review", inline, open, close, canManage, refresh}: {
    row: PaymentEvidence; initial?: "review" | "history"; inline?: boolean; open: (id: string) => void;
    close: () => void; canManage: boolean; refresh: () => void;
}) {
    const [view, setView] = useState<"history" | "review" | "mismatch">(initial);
    const [matchedOrder, setMatchedOrder] = useState<string>();
    const paid = !!row.order && !row.review_state;
    const closed = closedReport(row);
    const sheet = paid || closed ? "history" : view;
    const ref = row.order || row.reference;
    const receiptNeeded = row.review_state === "receipt_needed";
    const reviewHref = canManage && !paid && !closed && !receiptNeeded ? hubOrderHref(row) : null;
    const canLink = canManage && !!row.claim_id && (row.linked_by_staff || !ref);
    const report = paymentReports(row)[0];
    const subtitle = [row.name || "Customer", CHANNEL_CONFIG[row.channel as Channel]?.label, ref].filter(Boolean).join(" · ");
    const title = sheet === "history" ? "Payment history" : sheet === "review" ? "Review payment" : "Reference mismatch";
    const openReport = (id: string) => { close(); open(id); };
    const confirm = reviewHref && matchedOrder === reviewHref
        ? <a className={s.paymentVerify} href={reviewHref} target="_blank" rel="noopener noreferrer">Confirm in Hub</a>
        : <button type="button" disabled>Confirm in Hub</button>;
    const referenceMismatch = <button type="button" data-payment-mismatch
        onClick={() => { setMatchedOrder(undefined); setView("mismatch"); }}>Reference mismatch</button>;
    if (inline && sheet === "review") {
        return <section className={s.workspaceCard} aria-label="Selected payment review" data-payment-card>
            <h2>{title}</h2>
            <p>{receiptNeeded ? "Match a receipt to move this report forward." : `${hubStatus(row)}. Confirm payment against the order in Hub.`}</p>
            <dl className={s.pendingFacts}>
                <div><dt>Order</dt><dd>{hubOrderHref(row) ? <HubOrderLink row={row}/> : row.hub_id ? "Hub order unavailable" : "Order not linked"}</dd></div>
                <div><dt>Order total</dt><dd>{amount(row.currency, row.amount)}</dd></div>
                <div><dt>Reference</dt><dd>{ref || "Unavailable"}</dd></div>
            </dl>
            <PaymentOrderProgress row={row}/>
            <HubTransaction value={row.hub_transaction}/>
            {canManage && row.claim_id && <SaveReceiptCode key={row.claim_id} row={row} refresh={refresh}/>}
            {canManage && reviewHref && <label className={s.paymentMatch}>
                <input type="checkbox" disabled={!reviewHref} checked={!!reviewHref && matchedOrder === reviewHref}
                    onChange={event => setMatchedOrder(event.currentTarget.checked ? reviewHref ?? undefined : undefined)}/>
                I matched the payment to this order
            </label>}
            <div className={s.paymentSheetActions}>
                {referenceMismatch}{reviewHref && confirm}
                {!reviewHref && canLink && row.claim_id && <OrderLink claim={row.claim_id}
                    previous={row.linked_by_staff ? row.hub_id : undefined} linkVersion={row.link_version}
                    allowRelink receiptNeeded={receiptNeeded} refresh={refresh}/>}
            </div>
        </section>;
    }
    const content = <>
        {sheet === "history" ? <PaymentHistory row={row} open={openReport}/> : <>
            <dl className={s.reviewFacts}>
                <div><dt>Order</dt><dd>{row.hub_id && ref ? <HubOrderLink row={row}/> : "Order not linked"}</dd></div>
                {row.amount != null && <div><dt>Order total</dt><dd>{amount(row.currency, row.amount)}</dd></div>}
            </dl>
            <div className={s.reviewHighlight}>
                <strong>{hubStatus(row)}</strong>
                {row.confirmed_amount && <span>{amount(row.currency, row.confirmed_amount)} confirmed in Hub</span>}
                {row.confirmed_at && <span>{stamp(row.confirmed_at)}</span>}
            </div>
            <PaymentOrderProgress row={row}/>
            <HubTransaction value={row.hub_transaction}/>
            {sheet === "review" && canManage && row.claim_id &&
                <SaveReceiptCode key={row.claim_id} row={row} refresh={refresh}/>}
            {report?.quote && <blockquote className={s.reviewFacts}>{report.quote}</blockquote>}
        </>}
        {sheet === "mismatch" && <>
            <p>Leave the report Pending while you check the reference with the customer or review the suggested orders.</p>
        </>}
        {sheet === "review" && <>
            {reviewHref && <label className={s.paymentMatch}>
                <input type="checkbox" checked={matchedOrder === reviewHref}
                    onChange={event => setMatchedOrder(event.currentTarget.checked ? reviewHref : undefined)}/>
                I matched the payment to this order
            </label>}
            <p>{receiptNeeded ? "Match the receipt to this order. The report stays Pending until Hub verifies the payment." : "Confirm payment in Hub. Neema updates the queue after Hub verifies the payment."}</p>
            <div className={s.paymentSheetActions}>
                {referenceMismatch}
                <button type="button" onClick={() => setView("history")}>Payment history</button>
                <button type="button" onClick={() => openReport(row.conversation_id)}>Open chat</button>
            </div>
        </>}
        {sheet !== "history" && canManage && row.claim_id &&
            (sheet === "mismatch" || !reviewHref && canLink) &&
            <OrderLink claim={row.claim_id} previous={row.linked_by_staff ? row.hub_id : undefined} linkVersion={row.link_version} allowRelink receiptNeeded={receiptNeeded}
                refresh={() => { setMatchedOrder(undefined); if (inline) setView("review"); else close(); refresh(); }}/>}
        {inline && sheet === "mismatch" && canManage && row.claim_id && row.linked_by_staff && row.hub_id &&
            <OrderLink claim={row.claim_id} previous={row.hub_id} linkVersion={row.link_version} refresh={refresh}/>}
        <div className={s.paymentSheetActions} data-footer>
            <button type="button" onClick={close}>{sheet === "history" ? "Done" : "Cancel"}</button>
            {sheet === "review" && reviewHref && confirm}
            {sheet !== "review" && <button type="button" onClick={() => openReport(row.conversation_id)}>Open chat</button>}
            {sheet === "mismatch" && <button type="button" onClick={() => setView("review")}>Back to payment review</button>}
        </div>
    </>;
    return inline ? <section className={s.workspaceCard} aria-label="Selected payment review">
        <h2>{title}</h2>{content}
    </section> : <InboxReviewSheet title={title} subtitle={subtitle} close={close}>{content}</InboxReviewSheet>;
}

export function paymentOrder(sort: string) {
    return (a: PaymentEvidence, b: PaymentEvidence) =>
        (sort === "Dispatch first" ? dispatchPriority(a) - dispatchPriority(b) : 0)
        || (sort === "Oldest first" ? -1 : 1) * (Date.parse(b.at) - Date.parse(a.at));
}

export function PaymentList({payments, paid, search, changeSearch, channel, open, canManage, inspect, selected, compact, desktopPayments}: PaymentProps) {
    const [sort, setSort] = useState(paid ? "Dispatch first" : "Newest first");
    const matches = (row: PaymentEvidence) => paymentMatches(row, channel, search);
    const rows = (paid ? payments.paid : payments.pending).filter(matches)
        .sort(paymentOrder(sort));
    const closed = payments.closed.filter(matches).sort((a,b)=>Date.parse(b.at)-Date.parse(a.at));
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
                    {paid && row.fulfillment && <span className={s.pendingQuote}>{row.fulfillment}</span>}
                </span>
            </button>;
        }
        return <PaymentRow key={key} row={row} open={open} canManage={canManage}
            inspect={inspect} selected={selected} refresh={payments.refresh}/>;
    };
    return <div className={s.payments} data-paid={paid} data-compact={compact || undefined}
        data-payment-list={desktopPayments || undefined}>
        {!compact && <header className={s.paymentQueueHeading}>
            <div><h2>{paid ? "Paid queue" : "Pending queue"}</h2>
                <span>{CHANNEL_CONFIG[channel as Channel]?.label ?? "All channels"}</span></div>
            <p>{paid ? "Payments confirmed in Hub." : "Payment reports awaiting verification in Hub."}</p>
        </header>}
        <div className={s.sort}>
            <span aria-live="polite">{payments.error ? "Unavailable" : payments.loading ? "Checking Hub…" :
                (paid ? "Confirmed in Hub" : "Payment reports") + " · " + rows.length + (payments.incomplete || payments.more ? " · Partial list" : "")}</span>
            <button onClick={()=>setSort(sort === "Dispatch first" ? "Newest first" : sort === "Newest first" ? "Oldest first" : paid ? "Dispatch first" : "Newest first")}>
                <ArrowDownWideNarrow size={15}/>{sort}
            </button>
            {!compact && <InboxSearch payments value={search} change={changeSearch}/>}
        </div>
        {(payments.more || (!payments.loading && (payments.incomplete || payments.error))) &&
            <div role="status" className={s.warning}>
                {!payments.loading && (payments.incomplete || payments.error) && <>
                    <span>{payments.error ? "Couldn’t load payment records." : payments.unchecked
                        ? payments.unchecked + (payments.unchecked === 1 ? " Hub order still to check" : " Hub orders still to check")
                        : "Some orders couldn’t be verified."}</span>
                    <button onClick={payments.refresh}>{payments.unchecked ? "Refresh" : "Retry"}</button>
                </>}
                {payments.more && <button disabled={payments.loading} onClick={payments.moreOrders}><History size={14} aria-hidden/>Check older Hub orders</button>}
            </div>}
        {!rows.length && !payments.more && !payments.incomplete && !payments.loading && !payments.error &&
            <p className={s.empty}>No matching {paid ? "payments confirmed in Hub" : "payment claims"}.</p>}
        {rows.map(renderRow)}
        {!paid && closed.length > 0 && <details className={s.closed}>
            <summary>Cancelled and refunded reports ({closed.length})</summary>
            {closed.map(renderRow)}
        </details>}
    </div>;
}
