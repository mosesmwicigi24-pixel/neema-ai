import { useEffect, useState } from "react";
import { ExternalLink, Landmark, MessageCircle, Sparkles, UserRound } from "lucide-react";
import { conversationsApi, type ConversationFollowUp, type FollowUpExchange, type FollowUpMessage } from "@/lib/api";
import { hubOrderHref } from "@/lib/inboxEvidence";
import { templatePreview } from "@/lib/messageKinds";
import s from "./SunriseInbox.module.css";

function time(at: string) {
    return new Date(at).toLocaleString("en-KE", {dateStyle: "medium", timeStyle: "short"});
}

function text(message: FollowUpMessage) {
    return message.text || (message.media_type ? "Attachment · view in chat" : "Message text unavailable");
}

function HubSource({ hub }: {hub: NonNullable<FollowUpExchange["hub"]>}) {
    const link = hubOrderHref({ order: hub.number || undefined, hub_id: hub.id ?? undefined });
    return <div>
        <h3><Landmark size={15} aria-hidden/>Hub update</h3>
        <p>{!hub.available ? "Order status was unavailable when Neema checked."
            : hub.update || "Order record found"}</p>
        {hub.number && (link
            ? <a className={s.hubReceipt} href={link} target="_blank" rel="noopener noreferrer">
                {hub.number} <ExternalLink size={13} aria-hidden/>
            </a>
            : <p>{hub.number}</p>)}
        {hub.checked_at && <time dateTime={hub.checked_at}>Confirmed at {time(hub.checked_at)}</time>}
        {hub.last_confirmed?.map(({ at, update }) => <p key={at + update}>
            Last confirmed · {update} <time dateTime={at}>{time(at)}</time>
        </p>)}
        {(hub.status || hub.payment_status || hub.fulfillment_status) && <details className={s.followUpDetails}>
            <summary>Staff details</summary>
            <dl>{([
                ["Order", hub.status], ["Payment", hub.payment_status], ["Fulfilment", hub.fulfillment_status],
            ] as const).map(([label, value]) => value &&
                <div key={label}><dt>{label}</dt><dd>{value.replace(/_/g, " ")}</dd></div>)}</dl>
        </details>}
    </div>;
}

function Exchange({ exchange }: {exchange: FollowUpExchange}) {
    const { questions, hub, team, reply, kind } = exchange;
    const delivery = reply.delivery === "unknown" ? "Delivery unconfirmed"
        : reply.delivery === "failed" ? "Delivery failed" : null;
    return <article className={s.followUpCard}>
        {kind !== "hub_update" && <div>
            <h3><MessageCircle size={15} aria-hidden/>{kind === "team" ? "Customer message before the team answer" : "What the customer asked"}</h3>
            {questions.length ? questions.map(message => <p key={message.id}>{text(message)}</p>)
                : <p>Linked customer message unavailable.</p>}
        </div>}
        {hub && <HubSource hub={hub}/>}
        {team && <div>
            <h3><UserRound size={15} aria-hidden/>{team.name || "Staff"} · Answer for the customer</h3>
            <p>{team.text}</p>
            {team.internal_note && <details className={s.followUpDetails}>
                <summary>Internal note</summary>
                <p>{team.internal_note}</p>
            </details>}
        </div>}
        <div className={s.followUpReply}>
            <h3><Sparkles size={15} aria-hidden/>{kind === "hub_update" ? "Neema’s order notification" : "Neema’s reply"}</h3>
            <p>{templatePreview(reply.text, "outbound") || text(reply)}</p>
            <time dateTime={reply.at}>{time(reply.at)}</time>{delivery && <strong> · {delivery}</strong>}
        </div>
    </article>;
}

export function FollowUpView({ id, close }: {id: string; close: () => void}) {
    const [data, setData] = useState<ConversationFollowUp>();
    const [failed, setFailed] = useState(false);
    const [retry, setRetry] = useState(0);
    useEffect(() => {
        let active = true;
        let busy = false;
        async function load() {
            if (busy || document.hidden) return;
            busy = true;
            try {
                const result = await conversationsApi.followUp(id);
                if (active) { setData(result); setFailed(false); }
            } catch {
                if (active) { setData(undefined); setFailed(true); }
            } finally {
                busy = false;
            }
        }
        void load();
        const timer = setInterval(load, 20000);
        document.addEventListener("visibilitychange", load);
        return () => {
            active = false;
            clearInterval(timer);
            document.removeEventListener("visibilitychange", load);
        };
    }, [id, retry]);

    return <section className={s.journey} aria-label="Conversation follow-up">
        <div className={s.journeyNav}><h2 className="text-sm font-bold">Follow-up</h2><button onClick={close}>Back to chat</button></div>
        <div className={s.followUpFeed}>
            {failed ? <button onClick={() => { setFailed(false); setRetry(n => n + 1); }}>Follow-up unavailable · Retry</button>
                : !data ? <p role="status">Loading follow-up…</p>
                : <>
                    {data.latest_customer && <article className={s.followUpCard}><div>
                        <h3><MessageCircle size={15} aria-hidden/>Latest customer message</h3>
                        <p>{text(data.latest_customer)}</p>
                        <time dateTime={data.latest_customer.at}>{time(data.latest_customer.at)}</time>
                    </div></article>}
                    {data.exchanges.map(exchange => <Exchange key={exchange.reply.id} exchange={exchange}/>)}
                    {!data.exchanges.length && <p>No linked Hub updates or team answers in this follow-up history.</p>}
                </>}
        </div>
    </section>;
}
