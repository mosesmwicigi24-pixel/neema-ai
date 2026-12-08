import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlarmClock, ArrowDownWideNarrow, BadgeCheck, ChevronRight, Clock3, Hand, LayoutGrid, MessagesSquare, Search, Wallet } from "lucide-react";
import { Avatar } from "@/components/ui/Avatar";
import { conversationsApi, type InboxSummary, type PaymentEvidence } from "@/lib/api";
import { CHANNEL_CONFIG } from "@/lib/channels";
import { countryName } from "@/lib/utils";
import type { Channel } from "@/types";
import { splitEvidence } from "@/lib/inboxEvidence";
import s from "./SunriseInbox.module.css";

const tabs = [
    ["all", "Chats", MessagesSquare], ["needs", "Needs you", Hand],
    ["due", "Follow-ups", AlarmClock], ["pending", "Pending", Wallet], ["paid", "Paid", BadgeCheck],
] as const;
export type Queue = typeof tabs[number][0];
export type Owner = "all" | "yours" | "team" | "human";
export type Read = "all" | "unread" | "read";

export function Country({ iso }: {iso?: string}) {
    if (!iso || !/^[a-z]{2}$/i.test(iso)) return null;
    const flag = Array.from(iso.toUpperCase(), c => String.fromCodePoint(127397 + c.charCodeAt(0))).join("");
    return <span className={s.country}><span aria-hidden>{flag}</span>{countryName(iso)}</span>;
}

export function ChannelIcon({ channel }: {channel: string}) {
    return <span className={s.icon} data-channel={channel} aria-hidden>
        {channel === "all" ? <LayoutGrid/> : CHANNEL_CONFIG[channel as Channel]?.icon}
    </span>;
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
    const read = useCallback(async (previous?: PaymentPage) => {
        if (!agent) return;
        const request = ++sequence.current;
        set(old => old && {...old, loading:true});
        try {
            const page = await conversationsApi.paymentReview(open, previous?.before ?? undefined);
            if (request !== sequence.current) return;
            set({agent, items:[...(previous?.items ?? []), ...page.items], before:page.before,
                unchecked:page.unchecked, incomplete:page.incomplete || !!previous?.incomplete});
        } catch {
            // Do not display a stale approval after a failure or an access change.
            if (request === sequence.current) set({agent, items:[], before:null, incomplete:true, error:true});
        }
    }, [agent, open]);

    useEffect(() => {
        if (!agent) { set(undefined); return; }
        void read();
        // Never crawl the entire Hub on a poll. Older pages are staff initiated.
        const timer = window.setInterval(() => {
            if (!document.hidden) void read();
        }, 180000);
        return () => { sequence.current++; window.clearInterval(timer); };
    }, [agent, read]);

    const current = data?.agent === agent ? data : undefined;
    const lists = useMemo(() => splitEvidence(current?.items ?? []), [current]);
    return {...lists, incomplete: current?.incomplete ?? true, loading: !current || current.loading,
        unchecked:current?.unchecked, error: current?.error, more: !!current?.before,
        moreOrders: () => { if (current?.before && !current.loading) void read(current); },
        refresh: () => void read()};
}

type Payments = ReturnType<typeof usePayments>;
export function SunriseTabs({queue, choose, payments, allowed, summary, thread = false}: {
    queue: Queue; choose:(q:Queue)=>void; payments: Payments; allowed:boolean; summary: InboxSummary|null; thread?:boolean;
}) {
    const count = (rows: PaymentEvidence[]) => new Set(rows.map(r => r.person)).size;
    const counts = {all: summary?.total, needs: summary?.needs, due:summary?.due,
        pending: payments.error || payments.loading || payments.more || payments.incomplete ? undefined : count(payments.pending),
        paid: payments.incomplete || payments.loading ? undefined : count(payments.paid)};
    return <div className={thread ? s.compact : s.mast}>
        {!thread && <h1>Inbox</h1>}
        <nav className={s.tabs} aria-label="Inbox views">
            {tabs.map(([key,label,Icon]) => {
                if (!allowed && (key === "paid" || key === "pending")) return null;
                const n = counts[key];
                const display = n == null ? "–" : n > 999 ? "999+" : key === "paid" && payments.more ? n + "+" : n;
                return <button key={key} data-view={key} aria-pressed={key===queue} onClick={()=>choose(key)}
                    aria-label={label + (n == null ? ", count unavailable" : ", " + display)}>
                    <span><Icon/>{display}</span>{label}
                </button>;
            })}
        </nav>
    </div>;
}

export function StatusFilters({read, setRead, owner, setOwner, unread}: {
    read:Read; setRead:(value:Read)=>void; owner:Owner; setOwner:(v:Owner)=>void; unread:number;
}) {
    return <>
        <div role="group" aria-label="Read status" className={s.read}>
            {(["all","unread","read"] as const).map((k,i)=>
                <button key={k} aria-pressed={read===k} onClick={()=>setRead(k)}>
                    {["All","Unread","Read"][i]}{k==="unread" && unread>0 && <small>{unread}</small>}
                </button>)}
        </div>
        <div role="group" aria-label="Handling the conversation" className={s.owner}>
            {(["all","yours","team","human"] as const).map((k,i)=>
                <button key={k} aria-pressed={owner===k} onClick={()=>setOwner(k)}>
                    {["Everyone","Yours","Your team","Human"][i]}
                </button>)}
        </div>
    </>;
}

export function PaymentSearch({value, change}:{value:string; change:(value:string)=>void}) {
    return <label className={s.search}><Search size={16}/><input type="search" autoComplete="off" data-1p-ignore
        value={value} onChange={e=>change(e.target.value)} placeholder="Search name or order" aria-label="Search name or order"/></label>;
}

export function PaymentList({payments, paid, search, channel, open}: {
    payments:Payments; paid:boolean; search:string; channel:string; open:(id:string)=>void;
}) {
    const [reverse, sort] = useState(false);
    const [expanded, show] = useState("");
    const groups = new Map<string, PaymentEvidence[]>();
    const term = search.trim().toLowerCase();
    const rows = (paid ? payments.paid : payments.pending)
        .filter(r => (channel === "all" || r.channel === channel) && [r.name, r.order, r.reference, r.quote].some(v => !term || v?.toLowerCase().includes(term)))
        .sort((a,b) => (reverse ? -1 : 1) * (Date.parse(b.at)-Date.parse(a.at)));
    for (const r of rows) {
        if (!groups.has(r.person)) groups.set(r.person, []);
        groups.get(r.person)!.push(r);
    }
    const Icon = paid ? BadgeCheck : Clock3;
    return <div className={s.payments} data-paid={paid}>
        <p className={s.notice}><Icon size={17}/>{paid ? "Staff confirmed these payments in Hub." : "Customer reported payment. Awaiting a matching staff confirmation in Hub."}</p>
        <div className={s.sort}><span aria-live="polite">{payments.loading ? "Checking Hub…" : payments.error ? "Unavailable" :
            groups.size + (groups.size===1 ? " customer" : " customers")}</span>
            <button onClick={()=>sort(!reverse)}><ArrowDownWideNarrow size={15}/>{reverse?"Oldest":"Newest"} first</button>
        </div>
        {!payments.loading && (payments.incomplete || payments.error) && <div role="status" className={s.warning}>
            {payments.error ? "Couldn’t load payment records." : payments.unchecked
                ? (payments.unchecked === 1 ? "1 Hub order still to check. " : payments.unchecked+" Hub orders still to check. ") + "Partial list."
                : "Some orders couldn’t be verified. Lists may be incomplete."}
            <button onClick={payments.refresh}>{payments.unchecked ? "Refresh" : "Retry"}</button></div>}
        {payments.more && <button className={s.load} disabled={payments.loading} onClick={payments.moreOrders}>Check older Hub orders · partial list</button>}
        {!groups.size && !payments.more && !payments.incomplete && !payments.loading && !payments.error && <p className={s.empty}>No matching {paid ? "staff-confirmed payments" : "payment claims"}.</p>}
        {[...groups].map(([person, entries])=>{
            const first = entries[0], active = expanded===person;
            const name = first.name || "Customer";
            return <section key={person}>
                <button className={s.person} aria-expanded={active} onClick={()=>show(active ? "" : person)}>
                    <span className={s.photo}><Avatar name={name} src={first.avatar_url} size={46}/><ChannelIcon channel={first.channel}/></span>
                    <span className={s.detail}>
                        <strong>{name}</strong><span><Country iso={first.country_iso}/> {first.order || first.reference || "Unmatched claim"}</span>
                        {paid ? <b>{first.currency} {first.amount}</b> : <span className="line-clamp-2">{first.quote || "Open the conversation to check the wording."}</span>}
                        <em><Icon size={14}/>{paid?"Staff confirmed":"Awaiting verification"}{entries.length>1 && " · "+entries.length+" records"}</em>
                    </span>
                    <span className={s.when}>{new Date(first.at).toLocaleDateString(undefined,{month:"short",day:"numeric"})}
                        <ChevronRight size={16} style={{transform:active?"rotate(90deg)":undefined}}/></span>
                </button>
                {active && entries.map((r,i)=><div key={i} className={s.record}>
                    <b>{CHANNEL_CONFIG[r.channel as Channel]?.label || r.channel} · {new Date(r.at).toLocaleString()}</b>
                    <p>{paid ? r.order+" · "+r.currency+" "+r.amount+" · Staff confirmed in Hub" : [r.reference, r.quote || "No exact message linked."].filter(Boolean).join(" · ")}</p>
                    <button onClick={()=>open(r.conversation_id)}>Open conversation <ChevronRight size={14}/></button>
                </div>)}
            </section>;
        })}
    </div>;
}
