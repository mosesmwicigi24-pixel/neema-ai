import { ArrowRight, ArrowUpRight, Check, ChevronDown, CircleAlert, Clock3 } from "lucide-react";
import { useId, useState } from "react";
import type { PrivateCommentReply as PrivateReply } from "@/types";
import styles from "./PrivateCommentReply.module.css";

const statuses = {
    accepted: { label: "Accepted by Messenger", Icon: Check },
    failed: { label: "Send failed", Icon: CircleAlert },
    unknown: { label: "Send unconfirmed", Icon: Clock3 },
};

export function PrivateCommentReply({ reply, onOpenThread }: {
    reply: PrivateReply;
    onOpenThread: (conversationId: string) => void;
}) {
    const [expanded, setExpanded] = useState(false);
    const contentId = useId();
    const { label, Icon } = statuses[reply.status];
    const accepted = reply.status === "accepted";
    const conversationId = accepted ? reply.messenger_conversation_id : null;
    const externalUrl = accepted ? reply.thread_url || reply.page_inbox_url : null;
    const externalLabel = reply.thread_url ? "Meta Business Suite" : "Page inbox in Meta";

    return (
        <section aria-label="Private Messenger reply" className={styles.card} data-status={reply.status}>
            <div className={styles.header}>
                <div className={styles.identity}>
                    <span className={styles.channel} aria-hidden="true">
                        {/* eslint-disable-next-line @next/next/no-img-element */}
                        <img src="/inbox/messenger.png" alt="" width={24} height={24} />
                    </span>
                    <div className={styles.identityText}>
                        <p className={styles.title}>Private Messenger reply</p>
                        <p className={styles.status}><Icon size={13} aria-hidden="true" />{label}</p>
                    </div>
                </div>
                {conversationId ? (
                    <a className={styles.primary} aria-label="Open Messenger thread"
                        href={"/dashboard?conversation=" + encodeURIComponent(conversationId)}
                        onClick={(event) => {
                            if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                            event.preventDefault();
                            onOpenThread(conversationId);
                        }}>
                        Open thread <ArrowRight size={14} aria-hidden="true" />
                    </a>
                ) : externalUrl && (
                    <a className={styles.primary} href={externalUrl} target="_blank" rel="noopener noreferrer">
                        {reply.thread_url ? "Open in Meta" : "Open Page inbox"} <ArrowUpRight size={14} aria-hidden="true" />
                    </a>
                )}
            </div>
            <div className={styles.tools}>
                <button type="button" className={styles.disclosure} aria-expanded={expanded}
                    aria-controls={contentId} onClick={() => setExpanded(!expanded)}>
                    <ChevronDown size={15} aria-hidden="true" />{expanded ? "Hide message" : "View message"}
                </button>
                {conversationId && externalUrl && (
                    <a className={styles.secondary} href={externalUrl} target="_blank" rel="noopener noreferrer">
                        {externalLabel} <ArrowUpRight size={14} aria-hidden="true" />
                    </a>
                )}
            </div>
            <div id={contentId} className={styles.content} hidden={!expanded}>
                <p className={styles.message} dir="auto">{reply.text}</p>
                {reply.translation && (
                    <div className={styles.translation}>
                        <p className={styles.translationLabel}>English translation</p>
                        <p className={styles.message} lang="en">{reply.translation}</p>
                    </div>
                )}
            </div>
        </section>
    );
}
