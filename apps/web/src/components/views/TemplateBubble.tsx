import { ArrowUpRight, FileText, ReceiptText, TriangleAlert } from "lucide-react";
import type { OutreachBadge, templateSummary } from "@/lib/messageKinds";

export function TemplateBubble({ summary, text, badge, ai }: {
    summary: NonNullable<ReturnType<typeof templateSummary>>;
    text: string;
    badge: OutreachBadge | null;
    ai: boolean;
}) {
    const delivery = badge?.label;
    const warning = badge?.tone === "warn";
    return <div className="grid gap-2 [overflow-wrap:anywhere]">
        <div className="flex items-center gap-2 text-xs font-semibold">
            <FileText size={15} aria-hidden className="shrink-0"/>
            <span>Template summary{summary.recipient && " · " + summary.recipient}</span>
        </div>
        {summary.order && <div className="font-medium">{summary.order}</div>}
        {summary.status && <p className="text-[13px] leading-relaxed text-balance">{summary.status}</p>}
        {summary.receipt && <a className="inline-flex w-fit items-center gap-2 rounded-lg border border-current/30 px-3 min-h-10 font-semibold hover:underline"
            href={summary.receipt} target="_blank" rel="noopener noreferrer">
            <ReceiptText size={15} aria-hidden/>View receipt<ArrowUpRight size={14} aria-hidden/>
        </a>}
        <div className="flex flex-wrap justify-between items-baseline gap-x-4 gap-y-1 border-t border-current/20 pt-1.5 text-[11px]">
            <details className="min-w-0">
                <summary className="cursor-pointer">Saved details</summary>
                <p className="pt-1 whitespace-pre-wrap">{text}</p>
            </details>
            {delivery && <span className="flex gap-1 items-center" style={{color: ai ? (warning ? "#fcd34d" : "#cbd5e1") : "#0a2e05"}}>
                {warning && <TriangleAlert size={13} aria-hidden className="shrink-0"/>}
                {delivery[0].toUpperCase() + delivery.slice(1)}
            </span>}
            {badge?.detail && <span>{badge.detail}</span>}
        </div>
    </div>;
}
