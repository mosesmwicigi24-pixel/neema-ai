import type { PrivateCommentReply as PrivateReply } from "@/types";

const statusLabel = {
    accepted: "Accepted by Messenger",
    failed: "Send failed",
    unknown: "Send unconfirmed",
};

export function PrivateCommentReply({ reply }: { reply: PrivateReply }) {
    return (
        <section aria-label="Private Messenger reply" className="mt-2 min-w-0 rounded-lg border border-slate-300 bg-slate-50 px-3 text-slate-900">
            <details className="group" open>
                <summary className="flex min-h-11 cursor-pointer list-none items-center justify-between gap-2 py-2 font-semibold">
                    <span>Private Messenger reply</span>
                    <span aria-hidden="true" className="text-slate-500 group-open:rotate-180">⌄</span>
                </summary>
                <p className="text-[11px] font-medium text-slate-600">{statusLabel[reply.status]}</p>
                <p className="my-2 whitespace-pre-wrap [overflow-wrap:anywhere]">{reply.text}</p>
                {reply.translation && (
                    <div className="my-2 border-t border-slate-200 pt-2 text-slate-700">
                        <p className="text-[11px] font-medium">English translation</p>
                        <p className="whitespace-pre-wrap [overflow-wrap:anywhere]">{reply.translation}</p>
                    </div>
                )}
                {reply.thread_url && reply.status === "accepted" && (
                    <a
                        className="mb-2 inline-flex min-h-11 items-center rounded-md px-2 font-semibold text-blue-800 underline underline-offset-2"
                        href={reply.thread_url}
                        target="_blank"
                        rel="noopener noreferrer"
                    >
                        Open Messenger thread
                    </a>
                )}
            </details>
        </section>
    );
}
