import { useMemo, useState } from "react";
import Image from "next/image";
import { ArrowUpRight, BadgeCheck, ChevronDown, ExternalLink, Clock3, History, Landmark, MessageCircle } from "lucide-react";
import type { ApiActivityEvent, PaymentEvidence } from "@/lib/api";
import { hubStatus, hubOrderHref, hubReceiptHref, hubRecordHref } from "@/lib/inboxEvidence";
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
                {partial && <small className="block text-[10px] font-normal">Partial list</small>}</span>
            <b>{expanded ? "Close" : "Review"}{rows.length > 1 && " (" + rows.length + ")"}</b><ChevronDown size={14}/>
        </button>
        {expanded && <div className={s.reviewList}>{rows.map((row, i) =>
            <section key={i}><time>{new Date(row.at).toLocaleString()}</time><EvidenceDetail row={row}/></section>
        )}</div>}
    </div>;
}

interface Props {
    onOpenChat: (id: string, at: string | null, messageId?: string | null) => void;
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
}

export function CustomerJourney({ onOpenChat, ordersAllowed, events, evidence, partial, paymentError, failed, loading,
    retry, close, closeLabel = "Close activity" }: Props) {
    const entries = useMemo(() => journeyEntries(events, evidence, ordersAllowed).reverse(), [events, evidence, ordersAllowed]);
    return <section className={s.journey} aria-label="Customer journey">
        <div className={s.journeyNav}>
            <h2>Activity history</h2>
            <button onClick={close}>{closeLabel}</button>
        </div>
        <div className={s.scope}>
            <span>Key updates across channels</span>
            {failed && <button onClick={retry}>Activity unavailable · Retry</button>}
            {loading && <span>Loading activity…</span>}
            {paymentError ? <span>Payment records unavailable</span> : partial && <span>Payment list incomplete</span>}
        </div>
        <div className={s.ledger} aria-busy={loading}>
            {!entries.length && !loading && !failed && <p>No activity yet.</p>}
            {entries.map((entry, i) => {
                const event = entry.kind === "activity" ? entry.event : null;
                const pay = entry.kind === "payment" ? entry.evidence : null;
                const fromNeema = event?.actor === "neema";
                const customerHref = ordersAllowed && event?.kind === "website_handoff"
                    ? hubRecordHref("customer", event.hub_customer_id) : null;
                const orderHref = ordersAllowed && event?.kind === "order"
                    ? hubRecordHref("order", event.hub_order_id) : null;
                const paidAmount = pay?.order ? [pay.currency, pay.amount].filter(Boolean).join(" ") : "";
                const source = event?.source_conversation_id ?? (pay?.claim_id ? pay.conversation_id : null);
                const Icon = pay ? pay.order ? BadgeCheck : Clock3 : History;
                const valid = entry.at && Number.isFinite(Date.parse(entry.at)) ? entry.at : null;
                const sameDayAsNext = valid && entries[i + 1]?.at && dayKey(valid) === dayKey(entries[i + 1].at!);
                return <div key={entry.key} data-connect={!!sameDayAsNext}>
                    {valid && (!i || dayKey(entries[i-1].at || "") !== dayKey(valid)) &&
                        <h3>{dayLabel(valid)}</h3>}
                    <div className={s.event} data-author={fromNeema ? "neema" : undefined}
                        data-status={pay ? pay.order ? "paid" : "pending" : undefined}>
                        <time dateTime={valid ?? undefined}>{valid ? clockTime(valid) : "—"}</time>
                        <span className={s.eventMarker} aria-hidden="true">
                            {fromNeema ? <Image src="/favicon-transparent.png" width={20} height={20} alt="" unoptimized/>
                                : <Icon size={15}/>}
                        </span>
                        <article>
                            {event && <><strong>{fromNeema && <span className="sr-only">Neema · </span>}{event.kind === "order" && "Order history · "}{event.label}{(event.count ?? 1) > 1 && " ×" + event.count}</strong>
                                {event.detail && <p>{event.detail}</p>}
                                {event.due_at && Number.isFinite(Date.parse(event.due_at)) &&
                                    <p>Scheduled for <time dateTime={event.due_at}>{dayLabel(event.due_at)} · {clockTime(event.due_at)}</time></p>}
                                {customerHref && <a className={s.activityChatLink} href={customerHref}
                                    target="_blank" rel="noopener noreferrer">
                                    Hub customer #{event.hub_customer_id} <ArrowUpRight size={13} aria-hidden/>
                                </a>}
                                {orderHref && <a className={s.activityChatLink} href={orderHref}
                                    target="_blank" rel="noopener noreferrer">
                                    Hub order {event.hub_order_number || `#${event.hub_order_id}`} <ArrowUpRight size={13} aria-hidden/>
                                </a>}</>}
                            {pay && <><strong>{pay.order ? "Staff confirmed in Hub" : "Customer reported payment"}</strong>
                                {hubOrderHref(pay) ? <p><HubOrderLink row={pay}/>
                                    {paidAmount && " · " + paidAmount}
                                </p> : <p>{description(pay)}</p>}
                                {pay.order && <details><summary>Review details</summary><EvidenceDetail row={pay}/></details>}</>}
                            {source && <div><a className={s.activityChatLink} href={"/dashboard?conversation=" + encodeURIComponent(source)}
                                onClick={e => {
                                    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
                                    e.preventDefault();
                                    onOpenChat(source, valid, event?.source_message_id);
                                }}>
                                View chat <ArrowUpRight size={13} aria-hidden/>
                            </a></div>}
                        </article>
                    </div>
                </div>;
            })}
        </div>
    </section>;
}
