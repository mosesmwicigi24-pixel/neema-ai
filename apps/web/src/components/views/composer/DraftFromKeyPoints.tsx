"use client";

import { useEffect, useId, useRef, useState } from "react";
import { PenLine } from "lucide-react";
import {
    Dialog, DialogContent, DialogDescription, DialogTitle, DialogTrigger,
} from "@/components/ui/dialog";
import { conversationsApi } from "@/lib/api";

const MAX_POINTS = 1200;
const FIELD = "w-full resize-y rounded-xl border border-[#dce5df] bg-white px-3 py-2.5 text-base leading-relaxed text-[#18372e] placeholder:text-stone-500 focus-visible:outline-2 focus-visible:outline-[#087766] dark:border-slate-600 dark:bg-slate-900 dark:text-slate-100";
const PRIMARY = "min-h-11 rounded-xl bg-[#176857] px-4 text-sm font-semibold text-white hover:bg-[#125646] disabled:opacity-50";
const SECONDARY = "min-h-11 rounded-xl border border-[#95c6b5] px-4 text-sm font-semibold text-[#176857] disabled:opacity-50 dark:text-emerald-200";

export function DraftFromKeyPoints({ conversationId, hasReply, onOpen, onUse }: {
    conversationId: string;
    hasReply: boolean;
    onOpen: () => void;
    onUse: (text: string) => void;
}) {
    const keyPointsId = useId();
    const draftId = useId();
    const [open, setOpen] = useState(false);
    const [points, setPoints] = useState("");
    const [draft, setDraft] = useState<string | null>(null);
    const [working, setWorking] = useState(false);
    const [failed, setFailed] = useState(false);
    const pending = useRef<AbortController | null>(null);
    const inserted = useRef(false);
    useEffect(() => () => pending.current?.abort(), []);

    function changeOpen(next: boolean) {
        if (next) {
            onOpen();
        } else {
            pending.current?.abort();
            pending.current = null;
            setWorking(false);
            setFailed(false);
        }
        setOpen(next);
    }

    async function generate() {
        if (!points.trim() || pending.current) return;
        const controller = new AbortController();
        pending.current = controller;
        setWorking(true);
        setFailed(false);
        try {
            const result = await conversationsApi.generateDraft(conversationId, points.trim(), controller.signal);
            if (controller.signal.aborted) return;
            if (!result.draft?.trim()) {
                setFailed(true);
                return;
            }
            setDraft(result.draft.trim());
        } catch {
            if (!controller.signal.aborted) setFailed(true);
        } finally {
            if (pending.current === controller) {
                pending.current = null;
                setWorking(false);
            }
        }
    }

    function useDraft() {
        if (!draft?.trim() || working || failed) return;
        inserted.current = true;
        onUse(draft.trim());
        changeOpen(false);
        setPoints("");
        setDraft(null);
    }

    return (
        <Dialog open={open} onOpenChange={changeOpen}>
            <DialogTrigger asChild>
                <button type="button" title="Draft from key points" aria-label="Draft from key points"
                    className="flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl bg-[#e7f3ed] text-[#166a57] hover:bg-[#d8ede2] focus-visible:outline-2 focus-visible:outline-[#087766] sm:h-10 sm:w-10 dark:bg-emerald-950 dark:text-emerald-200">
                    <PenLine size={18} aria-hidden/>
                </button>
            </DialogTrigger>
            <DialogContent className="max-h-[calc(100dvh-2rem)] gap-3 overflow-y-auto rounded-2xl border-[#dce5df] bg-white p-4 text-[#18372e] sm:p-6 dark:border-slate-600 dark:bg-[#101b30] dark:text-slate-100"
                onCloseAutoFocus={event => {
                    if (inserted.current) {
                        event.preventDefault();
                        inserted.current = false;
                    }
                }}>
                <DialogTitle className="pr-8 leading-tight">Draft from key points</DialogTitle>
                <DialogDescription className="text-stone-600 dark:text-slate-300">
                    Tell Neema what to cover, then review the reply before sending.
                </DialogDescription>
                <div className="grid gap-1.5">
                    <label htmlFor={keyPointsId} className="text-sm font-semibold">Key points</label>
                    <textarea id={keyPointsId} rows={3} maxLength={MAX_POINTS} className={FIELD}
                        placeholder="Quote the two shirts, include payment details, and ask which city to deliver to."
                        disabled={working} value={points} onChange={event => {
                            setPoints(event.target.value);
                            setDraft(null);
                            setFailed(false);
                        }}/>
                </div>
                {draft !== null && <div className="grid gap-1.5">
                    <label htmlFor={draftId} className="text-sm font-semibold">Draft reply</label>
                    <textarea id={draftId} rows={4} value={draft} className={FIELD}
                        onChange={event => setDraft(event.target.value)} disabled={working}/>
                </div>}
                {working && <p role="status" className="text-sm text-stone-600 dark:text-slate-300">Neema is drafting your reply…</p>}
                {failed && <p role="alert" className="text-sm text-red-700 dark:text-red-300">
                    Neema couldn’t finish the draft. Try again with your key points.
                </p>}
                <div className="flex flex-wrap justify-end gap-2">
                    <button type="button" onClick={() => void generate()} disabled={!points.trim() || working}
                        className={draft === null ? PRIMARY : SECONDARY}>
                        {draft === null ? "Generate draft" : "Regenerate"}
                    </button>
                    {draft !== null && <button type="button" onClick={useDraft}
                        disabled={!draft.trim() || working || failed}
                        className={PRIMARY}>
                        {hasReply ? "Add to reply" : "Use draft"}
                    </button>}
                </div>
            </DialogContent>
        </Dialog>
    );
}
