import { ArrowUpRight, FileText, Package, ReceiptText, TriangleAlert, Wallet } from "lucide-react";
import { paymentUpdateLines, type OutreachBadge, type templateSummary } from "@/lib/messageKinds";

export function TemplateBubble({ summary, badge, ai }: {
    summary: NonNullable<ReturnType<typeof templateSummary>>;
    badge: OutreachBadge | null;
    ai: boolean;
}) {
    const delivery = badge?.label;
    const warning = badge?.tone === "warn";
    const lines = paymentUpdateLines(summary.status);
    const { fields } = summary;
    return <div className="grid gap-2 [overflow-wrap:anywhere]">
        <div className="flex items-center gap-2 text-xs font-semibold">
            <FileText size={15} aria-hidden className="shrink-0"/>
            <span>Template summary{summary.recipient && " · " + summary.recipient}</span>
        </div>
        {summary.order && <div className="pl-[23px] font-medium">{summary.order}</div>}
        {lines ? <div className="grid grid-cols-[15px_minmax(0,1fr)] items-start gap-x-2 gap-y-1 text-[13px] leading-5">
            <Wallet size={15} aria-hidden className="mt-0.5 opacity-80"/>
            <span>{lines[0]}</span>
            <Package size={15} aria-hidden className="mt-0.5 opacity-80"/>
            <span>{lines[1]}.</span>
        </div> : summary.status && <p className="text-[13px] leading-relaxed">{summary.status}</p>}
        {summary.receipt && <a className="inline-flex items-center gap-2 rounded-lg bg-white/10 border border-current/30 px-2.5 min-h-10 font-semibold hover:underline"
            href={summary.receipt} target="_blank" rel="noopener noreferrer">
            <ReceiptText size={15} aria-hidden/>View receipt<ArrowUpRight size={14} aria-hidden className="ml-auto"/>
        </a>}
        <div className="flex flex-wrap justify-between items-baseline gap-x-4 gap-y-1 border-t border-current/20 pt-1.5 text-[11px]">
            <details className="min-w-0 open:w-full">
                <summary className="cursor-pointer py-1">Saved details</summary>
                <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 py-1 leading-relaxed">
                    <dt className="opacity-80">Template</dt><dd>{fields.template}</dd>
                    <dt className="opacity-80">First name</dt><dd>{fields.name}</dd>
                    {fields.order && <><dt className="opacity-80">Order</dt><dd>{fields.order}</dd></>}
                </dl>
            </details>
            {delivery && <span className="flex gap-1 items-center" style={{color: ai ? (warning ? "#fcd34d" : "#cbd5e1") : "#0a2e05"}}>
                {warning && <TriangleAlert size={13} aria-hidden className="shrink-0"/>}
                {delivery[0].toUpperCase() + delivery.slice(1)}
            </span>}
            {badge?.detail && <span>{badge.detail}</span>}
        </div>
    </div>;
}
