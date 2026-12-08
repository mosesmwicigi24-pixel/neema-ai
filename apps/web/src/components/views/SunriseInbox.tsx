import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { CalendarClock, History, Landmark, MessageCircle, Package, ReceiptText, ScanSearch, Truck, UserRoundCheck, ArrowDownWideNarrow, BadgeCheck, ChevronRight, WifiOff, RefreshCw, Clock3, Hand, LockKeyhole, UserRound, LayoutGrid, MessagesSquare, Search, Wallet, X } from "lucide-react";
import { Avatar } from "@/components/ui/Avatar";
import { conversationsApi, type CustomerGlance, type InboxSummary, type PaymentEvidence } from "@/lib/api";
import { CHANNEL_CONFIG } from "@/lib/channels";
import { countryName, displayName, formatPhone } from "@/lib/utils";
import type { Inbox } from "@/hooks/useInbox";
import type { Channel, Conversation } from "@/types";
import { chatNumber, handlingLabel } from "@/lib/customerFacts";
import { splitEvidence, closedReport } from "@/lib/inboxEvidence";
import { EvidenceDetail } from "./CustomerJourney";
import s from "./SunriseInbox.module.css";

const tabs = [
    ["all", "Chats", MessagesSquare], ["returning", "Returning", UserRoundCheck],
    ["attention", "Needs you", Hand], ["pending", "Payment pending confirmation", Wallet], ["paid", "Paid", BadgeCheck],
] as const;
export type Queue = typeof tabs[number][0];
export type Owner = "all" | "yours" | "team" | "waiting";

function Country({ iso, fallback }: {iso?: string | null; fallback?: string | null}) {
    const code = iso?.trim().toUpperCase();
    const valid = code && /^[A-Z]{2}$/.test(code);
    const label = valid ? countryName(code) : fallback?.trim();
    if (!label) return null;
    const flag = valid && Array.from(code, c => String.fromCodePoint(127397 + c.charCodeAt(0))).join("");
    return <span className={s.country}>{flag && <span aria-hidden>{flag}</span>}{label}</span>;
}

export function CustomerFacts({ conversation, agent, handler = conversation, locked, full }: {
    conversation: Conversation; agent?: string; handler?: Conversation; locked?: boolean; full?: boolean;
}) {
    // The CRM starts unstaged leads at New. Pickup is channel-specific.
    const stage = conversation.lead_stage?.trim() || "new";
    const { label, mine, assigned } = handlingLabel(handler, agent);
    return <span className={s.facts}>
        <Country iso={conversation.country_iso} fallback={conversation.country}/>
        <span className={s.stage} data-stage={stage} title={`Lead stage: ${stage}`}>
            {stage.replace(/_/g, " ")}
        </span>
        <span className={s.handler} data-mine={mine}
            title={locked ? "This colleague must release or transfer the chat first" : undefined}>
            {locked ? <LockKeyhole size={13} aria-label="Locked"/> : <UserRound size={13} aria-hidden/>}
            {full && assigned ? <span><span className={s.by}>Handled by </span>{mine ? "you" : label}</span> : label}
            {handler.channel !== conversation.channel && <span>· {CHANNEL_CONFIG[handler.channel]?.label || handler.channel}</span>}
        </span>
    </span>;
}

export function ThreadIdentity({ conversation: c, agent, locked, onProfile }: {
    conversation: Conversation; agent?: string; locked: boolean; onProfile?: () => void;
}) {
    const phone = formatPhone(chatNumber(c));
    const name = displayName(c.name, phone);
    const duplicate = phone && name.replace(/\D/g, "") === phone.replace(/\D/g, "") && !/\p{L}/u.test(name);
    return <div className={s.identity}>
        <div className={s.photo}>
            <Avatar name={name} customerKey={c.person_id || c.id} src={c.avatar_url} size={44}/>
            <ChannelIcon channel={c.channel}/>
        </div>
        <div className={s.contact}>
            {onProfile ? <button className={s.customerName} onClick={onProfile} title="View customer profile">{name}</button>
                : <strong className={s.customerName}>{name}</strong>}
            <div className={s.contactLine}>
                <span>{CHANNEL_CONFIG[c.channel]?.label || c.channel}</span>
                {phone && !duplicate && <bdi dir="ltr">{phone}</bdi>}
            </div>
        </div>
        <CustomerFacts conversation={c} agent={agent} locked={locked} full/>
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
    return <div className={s.stats} aria-label="Sales summary">
        {facts.lead_score != null && <span>Lead score <b>{facts.lead_score}/100</b></span>}
        {orders > 0 && <span>Past purchases <b>{orders}</b></span>}
        {money.map(m=><span key={m.currency}>Collected <b>{m.currency} {m.amount.toLocaleString("en-KE",{maximumFractionDigits:2})}</b></span>)}
    </div>;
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

type Payments = ReturnType<typeof usePayments>;
export function SunriseTabs({queue, choose, payments, allowed, summary, thread = false}: {
    queue: Queue; choose:(q:Queue)=>void; payments: Payments; allowed:boolean; summary: InboxSummary|null; thread?:boolean;
}) {
    const count = (rows: PaymentEvidence[]) => new Set(rows.map(r => r.person)).size;
    const counts = {all: summary?.total, returning: summary?.returning, attention: summary?.attention,
        pending: payments.error || payments.loading || payments.more || payments.incomplete ? undefined : count(payments.pending),
        paid: payments.incomplete || payments.loading ? undefined : count(payments.paid)};
    return <div className={thread ? s.compact : s.mast}>
        {!thread && <div className={s.heading}><h1>{queue === "pending" || queue === "paid" ? "Payment review" : "Inbox"}</h1>
            {summary && <span title="Human-held conversations across all channels">{summary.human} live</span>}
        </div>}
        <nav className={s.tabs} aria-label="Inbox views">
            {tabs.map(([key,label,Icon]) => {
                if (!allowed && (key === "returning" || key === "paid" || key === "pending")) return null;
                const n = counts[key];
                const display = n == null ? "–" : n > 999 ? "999+" : key === "paid" && payments.more ? n + "+" : n;
                return <button key={key} data-view={key} aria-pressed={key===queue} onClick={()=>choose(key)}
                    title={key === "returning" ? "Previous Hub buyers · read and unread chats" : key === "attention" ? "Unread chats that need you and follow-ups due" : key === "all" ? "All chats, everyone" : undefined}
                    aria-label={label + (n == null ? ", count unavailable" : ", " + display)}>
                    <span><Icon/>{display}</span>{label}
                </button>;
            })}
        </nav>
    </div>;
}

const handlers = [
    ["ai","Neema","Handled by Neema"],
    ["yours","Me","Assigned to me"],
    ["team","Colleagues","Assigned to another staff member"],
    ["waiting","Waiting","In human mode, awaiting assignment"],
] as const;

export function OwnerFilters({value, onChange}: {
    value: Owner | "ai"; onChange:(v:Owner | "ai")=>void;
}) {
    return <div role="group" aria-label="Handling the conversation" className={s.owner}>
        {handlers.map(([key,label,hint])=>
            <button key={key} data-handler={key} aria-pressed={value===key} onClick={()=>onChange(value===key ? "all" : key)}
                title={hint}>
                {label}
            </button>)}
    </div>;
}

export function InboxSearch({payments = false, value, change}: {
    payments?:boolean; value:string; change:(value:string)=>void;
}) {
    const [expanded, expand] = useState(false);
    const trigger = useRef<HTMLButtonElement>(null);
    const input = useRef<HTMLInputElement>(null);
    const label = payments ? "Search name or order" : "Search chats";
    const open = expanded || !!value;
    function close() {
        change("");
        expand(false);
        requestAnimationFrame(() => trigger.current?.focus());
    }
    return <>
        <button ref={trigger} type="button" data-tool="search" title={label} aria-label={label} aria-expanded={open}
            onClick={() => {
                if (open) input.current?.focus();
                else expand(true);
            }}><Search size={17}/></button>
        {open && <div className={s.search}>
            <Search size={16}/>
            {/* Keep password managers from mistaking this for the sign-in email. */}
            <input ref={input} type="search" name={payments ? "payment-search" : "chat-search"}
                inputMode="search" enterKeyHint="search" autoComplete="off" autoCorrect="off"
                autoCapitalize="none" spellCheck={false} data-1p-ignore data-lpignore="true"
                data-form-type="other" autoFocus={expanded} value={value} onChange={e=>change(e.target.value)}
                onKeyDown={e=>{if (e.key==="Escape") {e.preventDefault();close();}}}
                placeholder={label} aria-label={label}/>
            <button type="button" aria-label={value ? "Clear search" : "Close search"} onClick={close}><X size={17}/></button>
        </div>}
    </>;
}

const deskTime = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Africa/Nairobi", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
});

export function PaymentList({payments, paid, search, changeSearch, channel, open}: {
    payments:Payments; paid:boolean; search:string; changeSearch:(value:string)=>void; channel:string; open:(id:string, profile?:boolean)=>void;
}) {
    const [reverse, sort] = useState(false);
    const [expanded, show] = useState("");
    const groups = new Map<string, PaymentEvidence[]>();
    const term = search.trim().toLowerCase();
    const rows = (paid ? payments.paid : payments.pending)
        .filter(r => (channel === "all" || r.channel === channel) && [r.name, r.order, r.reference, r.quote, ...(r.products ?? []), ...(r.methods ?? [])].some(v => !term || v?.toLowerCase().includes(term)))
        .sort((a,b) => (reverse ? -1 : 1) * (Date.parse(b.at)-Date.parse(a.at)));
    for (const r of rows) {
        if (!groups.has(r.person)) groups.set(r.person, []);
        groups.get(r.person)!.push(r);
    }
    const Icon = paid ? BadgeCheck : Clock3;
    return <div className={s.payments} data-paid={paid}>
        <p className={s.notice}><Icon size={17}/>{paid ? "Staff confirmed in Hub" : "Customer reported · Awaiting Hub review"}</p>
        <div className={s.sort}><span aria-live="polite">{payments.loading ? "Checking Hub…" : payments.error ? "Unavailable" :
            groups.size + (groups.size===1 ? " customer" : " customers") + (payments.incomplete || payments.more ? " · Partial list" : "")}</span>
            <button onClick={()=>sort(!reverse)}><ArrowDownWideNarrow size={15}/>{reverse?"Oldest":"Newest"} first</button>
            <InboxSearch payments value={search} change={changeSearch}/>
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
        {!groups.size && !payments.more && !payments.incomplete && !payments.loading && !payments.error && <p className={s.empty}>No matching {paid ? "staff-confirmed payments" : "payment claims"}.</p>}
        {groups.size > 0 && <div aria-hidden className={s.headings}>
            <span>Customer · EAT</span><span>{paid ? "Products & total" : "Order reference"}</span>
            <span>{paid ? "Confirmed" : "Customer message"}</span><span>{paid ? "Order status" : "Review"}</span>
        </div>}
        {[...groups].map(([person, entries])=>{
            const first = entries[0], active = expanded===person;
            const name = first.name || "Customer";
            const single = entries.length === 1;
            const ReferenceIcon = paid ? Package : ScanSearch;
            const EvidenceIcon = paid ? ReceiptText : MessageCircle;
            return <section key={person} className={s.paymentGroup}>
                <div className={s.row}>
                    <button className={s.person} aria-expanded={active} onClick={()=>show(active ? "" : person)}>
                        <span className={s.photo}><Avatar name={name} customerKey={person || first.conversation_id} src={first.avatar_url} size={40}/><ChannelIcon channel={first.channel}/></span>
                        <span className={s.detail}>
                            <strong>{name}</strong>
                            <span className={s.byline}><Country iso={first.country_iso}/>
                                <time dateTime={first.at}><CalendarClock size={13} aria-hidden/>{deskTime.format(new Date(first.at))} EAT</time>
                            </span>
                            {entries.length > 1 && <em>{entries.length} records</em>}
                        </span>
                        <span className={s.reference}>
                            <ReferenceIcon size={15} aria-hidden/>
                            <span>
                                {paid && <b className={active && single ? "block" : "line-clamp-2"}>{first.products?.join(" · ") || "Items unavailable"}</b>}
                                <span>{first.order || first.reference || "No order matched"}</span>
                                {paid && <span className="block">Total {first.currency} {first.amount}</span>}
                            </span>
                        </span>
                        <span className={s.evidence}>
                            <EvidenceIcon size={15} aria-hidden/>
                            {paid ? <span><b className="block">{first.currency} {first.confirmed_amount ?? first.amount}</b>
                                <span>{first.methods?.join(" + ") || "Method unavailable"}</span></span>
                                : <span className={active && single ? "whitespace-pre-wrap" : "line-clamp-2"}>
                                    {first.quote || "Open the conversation to check the message."}
                                </span>}
                        </span>
                        <span className={s.when}>
                            {paid ? <><Truck size={15} aria-hidden/>{first.fulfillment || "Status unavailable"}</>
                                : active ? "Hide details" : "Review details"}
                            <ChevronRight aria-hidden size={15} style={{transform:active?"rotate(90deg)":undefined}}/>
                        </span>
                    </button>
                    <button className={s.profileLink} aria-label={"Profile for " + name} onClick={()=>open(first.conversation_id, true)}>
                        <UserRound size={15}/> Profile
                    </button>
                </div>
                {active && entries.map((r,i)=><div key={i} className={s.record}>
                    {single ? <div className={s.verification}>
                        <Landmark size={16} aria-hidden/>
                        <div><strong>Hub verification</strong>
                            <p>{paid ? "Staff confirmed this payment in Hub." : "No matching staff confirmation in these results."}</p>
                        </div>
                    </div> : <>
                        <b>{CHANNEL_CONFIG[r.channel as Channel]?.label || r.channel} · {deskTime.format(new Date(r.at))} EAT</b>
                        <EvidenceDetail row={r}/>
                    </>}
                    <div className={s.recordActions}>
                        <button onClick={()=>open(r.conversation_id)}><MessagesSquare size={14}/> Open conversation</button>
                        {r.conversation_id !== first.conversation_id && <button onClick={()=>open(r.conversation_id, true)}><UserRound size={14}/> View customer</button>}
                    </div>
                </div>)}
            </section>;
        })}
    </div>;
}
