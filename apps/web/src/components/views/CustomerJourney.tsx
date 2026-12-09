import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { BadgeCheck, ChevronDown, ExternalLink, Clock3, History, Landmark, MessageCircle, Sparkles, UserRound } from "lucide-react";
import type { Message } from "@/types";
import type { ApiActivityEvent, PaymentEvidence } from "@/lib/api";
import { templatePreview } from "@/lib/messageKinds";
import { hubStatus, hubOrderHref, hubReceiptHref } from "@/lib/inboxEvidence";
import { journeyEntries } from "@/lib/customerJourney";
import { clockTime, dayKey, dayLabel } from "@/lib/utils";
import s from "./SunriseInbox.module.css";

function description(e: PaymentEvidence) {
    return e.order ? [e.order, e.currency, e.amount].filter(Boolean).join(" · ")
        : e.reference || "No linked order in these results";
}

export function HubOrderLink({row}: {row: PaymentEvidence}) {
    const href = row.order ? hubReceiptHref(row) : hubOrderHref(row);
    const label = (row.order && !row.review_state ? "Receipt " : "Order ") + (row.order || row.reference);
    if (!href) return <strong>{label}</strong>;
    return <a className={s.hubReceipt} href={href} target="_blank" rel="noopener noreferrer"
        aria-label={label + " · Open order in Hub in a new tab"}>
        {label} <ExternalLink size={13} aria-hidden/>
    </a>;
}

export function EvidenceDetail({ row }: { row: PaymentEvidence }) {
    return <div className={s.proof}>
        <div><strong><MessageCircle size={14}/>{row.order ? "Order" : "Customer message"}</strong>
            {row.order ? <HubOrderLink row={row}/> : <p>{row.quote || "No exact message linked. Check the conversation."}</p>}
            {row.order && <p>Total {row.currency} {row.amount}{row.fulfillment && " · " + row.fulfillment}</p>}
        </div>
        <div><strong><Landmark size={14}/>Hub status</strong>
            <p>{hubStatus(row)}</p>
            {row.order ? <span>{[row.currency, row.confirmed_amount ?? row.amount].filter(Boolean).join(" ")}</span>
                : row.reference ? <HubOrderLink row={row}/> : <span>{description(row)}</span>}
            {row.review_state === "partial" && <p>{row.currency} {row.confirmed_amount} confirmed · Balance {row.currency} {row.balance}</p>}
            {row.methods && <p>{row.methods.join(" + ")}</p>}
        </div>
    </div>;
}

export function ThreadPayments({ rows, partial }: { rows: PaymentEvidence[]; partial: boolean }) {
    const [expanded, setExpanded] = useState(false);
    if (!rows.length) return null;
    const paid = !!rows[0].order;
    const Icon = paid ? BadgeCheck : Clock3;
    return <div className={s.paymentStrip} data-paid={paid}>
        <button aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
            <Icon size={16}/><span>{paid ? "Hub confirmed · " + rows[0].order : "Payment reported · " + hubStatus(rows[0])}
                {partial && <small className="block text-[11px] font-normal">Partial list</small>}</span>
            <b>{expanded ? "Close" : "Review"}{rows.length > 1 && " (" + rows.length + ")"}</b><ChevronDown size={14}/>
        </button>
        {expanded && <div className={s.reviewList}>{rows.map((row, i) =>
            <section key={i}><time>{new Date(row.at).toLocaleString()}</time><EvidenceDetail row={row}/></section>
        )}</div>}
    </div>;
}

interface Props {
    messages: Message[];
    events: ApiActivityEvent[];
    evidence: PaymentEvidence[];
    partial: boolean;
    ordersAllowed: boolean;
    failed: boolean;
    paymentError: boolean;
    loading: boolean;
    retry: () => void;
    close: () => void;
    closeLabel?: string;
    older: boolean;
    loadingOlder: boolean;
    loadOlder: () => void;
}

export function CustomerJourney({ ordersAllowed, messages, events, evidence, partial, paymentError, failed, loading,
    retry, close, closeLabel = "Back to chat", older, loadingOlder, loadOlder }: Props) {
    const [technical, showTechnical] = useState(true);
    const [messagesOnly, setMessagesOnly] = useState(false);
    const log = useRef<HTMLDivElement>(null);
    const atEnd = useRef(true);
    const steps = ordersAllowed ? events.filter(e => e.kind !== "flag" && e.level === "technical").length : 0;
    const entries = useMemo(() => journeyEntries(messages,
        messagesOnly ? [] : events.filter(e => technical || e.level !== "technical"),
        messagesOnly ? [] : evidence, ordersAllowed), [ordersAllowed, messages, events, evidence, technical, messagesOnly]);
    useLayoutEffect(() => {
        if (log.current && atEnd.current) log.current.scrollTop = log.current.scrollHeight;
    }, [entries]);
    return <section className={s.journey} aria-label="Customer journey">
        <div className={s.journeyNav}>
            <div role="group" aria-label="Journey views">
                <button aria-pressed={!messagesOnly} onClick={() => setMessagesOnly(false)}>All activity</button>
                <button aria-pressed={messagesOnly} onClick={() => setMessagesOnly(true)}>Messages</button>
            </div>
            <button onClick={close}>{closeLabel}</button>
        </div>
        {!messagesOnly && <div className={s.scope}>
            <span>Customer activity across channels · {ordersAllowed ? "Messages and payments" : "Message times"} from this chat</span>
            {steps > 0 && <label><input type="checkbox" checked={technical} onChange={e => showTechnical(e.target.checked)}/> Show Neema’s steps ({steps})</label>}
            {failed && <button onClick={retry}>Activity unavailable · Retry</button>}
            {loading && <span>Loading activity…</span>}
            {paymentError ? <span>Payment records unavailable</span> : partial && <span>Payment list incomplete</span>}
        </div>}
        <div ref={log} className={s.ledger} onScroll={e => {
            const el = e.currentTarget;
            atEnd.current = el.scrollHeight - el.scrollTop - el.clientHeight < 60;
        }}>
            {older && <button onClick={loadOlder} disabled={loadingOlder}>{loadingOlder ? "Loading…" : "Load earlier messages"}</button>}
            {!entries.length && !loading && <p>No entries to show.</p>}
            {entries.map((entry, i) => {
                const m = entry.kind === "message" ? entry.message : null;
                const event = entry.kind === "activity" ? entry.event : null;
                const pay = entry.kind === "payment" ? entry.evidence : null;
                const Icon = pay ? pay.order ? BadgeCheck : Clock3 : event ? History
                    : m?.direction === "inbound" ? MessageCircle : m?.sender === "ai" ? Sparkles : UserRound;
                const valid = entry.at && Number.isFinite(Date.parse(entry.at)) ? entry.at : null;
                return <div key={entry.key}>
                    {valid && (!i || dayKey(entries[i-1].at || "") !== dayKey(valid)) &&
                        <h3>{dayLabel(valid)}</h3>}
                    <div className={s.event} data-status={pay ? pay.order ? "paid" : "pending" : undefined}>
                        <time>{valid ? clockTime(valid) : "—"}</time><span><Icon size={15}/></span>
                        <article>
                            {m && <><strong>{m.direction === "inbound" ? "Customer" : m.sender === "ai" ? "Neema" : m.agent_name || "Staff"}</strong>
                                <p>{templatePreview(m.text, m.direction) || m.media_caption || m.media_type || "View in chat"}</p></>}
                            {event && <><strong>{event.kind === "order" && "Order history · "}{event.label}{(event.count ?? 1) > 1 && " ×" + event.count}</strong>
                                {event.detail && <p>{event.detail}</p>}</>}
                            {pay && <><strong>{pay.order ? "Staff confirmed in Hub" : "Customer reported payment"}</strong>
                                <p>{description(pay)}</p>
                                <details><summary>Review details</summary><EvidenceDetail row={pay}/></details></>}
                        </article>
                    </div>
                </div>;
            })}
        </div>
    </section>;
}
