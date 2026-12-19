import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Avatar } from "@/components/ui/Avatar";
import { conversationsApi } from "@/lib/api";
import { journeyEntries } from "@/lib/customerJourney";
import { clockTime, dayLabel } from "@/lib/utils";
import type { Agent } from "@/types";
import { InboxReviewSheet } from "./SunriseInbox";
import s from "./SunriseInbox.module.css";

export function QueueActivitySheet({id, agentId, subtitle, canSeeOrders, close, openFull}: {
    id: string; agentId?: string; subtitle: string; canSeeOrders: boolean; close: () => void; openFull: () => void;
}) {
    const {data, isPending, isError, refetch} = useQuery({
        queryKey: ["queue-activity", id, agentId, canSeeOrders],
        queryFn: () => conversationsApi.activity(id, "customer", true),
        retry: false,
        gcTime: 0,
    });
    const entries = journeyEntries(data?.events ?? [], [], canSeeOrders && !!data?.orders_visible)
        .slice(-4).reverse();
    return <InboxReviewSheet title="Activity history" subtitle={subtitle} close={close}>
        <p>Latest four events · Newest first</p>
        {isPending ? <p role="status">Loading activity…</p> : isError ? <div role="alert" className={s.reviewHighlight}>
            <strong>Couldn’t load activity.</strong><button type="button" onClick={() => void refetch()}>Retry</button>
        </div> : entries.length ? <ul className={s.reviewLines}>
            {entries.map(entry => entry.kind === "activity" && <li key={entry.key}>
                <div><strong>{entry.event.label}</strong>
                    {entry.at && Number.isFinite(Date.parse(entry.at)) &&
                        <time dateTime={entry.at}>{dayLabel(entry.at)} · {clockTime(entry.at)}</time>}
                    {entry.event.detail && <p>{entry.event.detail}</p>}
                </div>
            </li>)}
        </ul> : <div className={s.reviewFacts}>
            <strong>No activity yet</strong><p>Staff actions and customer updates will appear here.</p>
        </div>}
        <div className={s.paymentSheetActions} data-footer>
            <button type="button" onClick={close}>Done</button>
            <button type="button" onClick={openFull}>Open full activity</button>
        </div>
    </InboxReviewSheet>;
}

export function AssignTeammateSheet({subtitle, agents, canAssign, busy, assign, close, inline}: {
    subtitle: string; agents: Agent[]; canAssign: boolean; busy: boolean; assign: (agent: Agent) => Promise<boolean>;
    close: () => void; inline?: boolean;
}) {
    const [agentId, setAgentId] = useState("");
    const [failed, setFailed] = useState(false);
    const agent = agents.find(candidate => candidate.id === agentId);
    const content = <>
        <p>The teammate will own this conversation and handle replies.</p>
        {!canAssign ? <p role="status">Assignment changed. Ask the current owner to hand over the conversation.</p>
            : agents.length ? <div role="group" aria-label="Available teammates" className={s.teammateChoices}>
                {agents.map(candidate => <button type="button" key={candidate.id} aria-pressed={agentId === candidate.id}
                    disabled={busy} onClick={() => { setAgentId(candidate.id); setFailed(false); }}>
                    <Avatar name={candidate.name} size={32}/>
                    <span><strong>{candidate.name}</strong>
                        {candidate.department && <small>{candidate.department}</small>}
                    </span>
                </button>)}
            </div> : <p role="status">No teammates are available.</p>}
        {agent && canAssign && <p>Automated replies will pause when {agent.name} is assigned.</p>}
        {failed && <p role="alert">Couldn’t assign this conversation. Check the teammate and try again.</p>}
        <div className={s.paymentSheetActions} data-footer>
            <button type="button" onClick={close} disabled={busy}>{inline ? "Back to Action needed" : "Cancel"}</button>
            <button type="button" data-primary disabled={!canAssign || !agent || busy} onClick={async () => {
                if (!agent) return;
                setFailed(false);
                if (!await assign(agent)) setFailed(true);
            }}>{busy ? "Assigning…" : agent ? "Assign to " + agent.name : "Assign to teammate"}</button>
        </div>
    </>;
    return inline ? <section className={s.workspaceCard} aria-label="Assign to teammate">
        <h2>Assign to teammate</h2>{content}
    </section> : <InboxReviewSheet title="Assign to teammate" subtitle={subtitle} close={() => { if (!busy) close(); }}>
        {content}
    </InboxReviewSheet>;
}

export function DeliveryDecision({message, onDraft, cancel, assign, inline}: {
    message?: string; inline?: boolean; onDraft: (text: string) => void; cancel: () => void; assign?: () => void;
}) {
    const [decision, setDecision] = useState<"split" | "single">();
    const draft = decision === "split"
        ? "Please confirm which items should go to each address, and send the delivery address and recipient contact for each shipment. We’ll check the schedule and any additional cost before confirming."
        : decision === "single"
            ? "Please confirm the one address and recipient contact for the whole order. We’ll check delivery and get back to you."
            : null;
    return <>
        {message && <blockquote className={s.reviewFacts}>{message}</blockquote>}
        <p>Review where the order should go before confirming delivery in Hub.</p>
        {inline && <strong className={s.decisionLabel}>Staff decision</strong>}
        <div className={inline ? s.deliveryOptions : s.paymentSheetActions} role="group" aria-label="Staff decision">
            <button type="button" aria-pressed={decision === "split"} onClick={() => setDecision("split")}>Ask for split-delivery details</button>
            <button type="button" aria-pressed={decision === "single"} onClick={() => setDecision("single")}>Confirm one delivery address</button>
        </div>
        <div className={s.reviewFacts}><strong>Reply preview</strong>
            <p>{draft ?? "Choose a delivery option to preview the reply."}</p>
        </div>
        <div className={s.paymentSheetActions} data-footer>
            <button type="button" onClick={cancel}>{inline ? "Back to Action needed" : "Return to Action"}</button>
            {assign && <button type="button" onClick={assign}>Assign to teammate</button>}
            <button type="button" data-primary disabled={!draft} onClick={() => { if (draft) onDraft(draft); }}>
                Open reply draft
            </button>
        </div>
    </>;
}
