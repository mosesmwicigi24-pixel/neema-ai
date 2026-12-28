"use client";

import { useEffect, useState } from "react";
import { Brain, ChevronDown } from "lucide-react";
import { apiErrorInfo, conversationsApi, type StaffMemory } from "@/lib/api";
import { timeAgo } from "@/lib/utils";

const MAX = 1000;

export function StaffMemoryControl({convId, onDirtyChange}: {convId: string; onDirtyChange?: (dirty: boolean) => void}) {
    const [open, setOpen] = useState(false);
    const [current, setCurrent] = useState<StaffMemory | null>(null);
    const [draft, setDraft] = useState("");
    const [hold, setHold] = useState(false);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState("");
    const [conflict, setConflict] = useState<StaffMemory | null>(null);
    const [saved, setSaved] = useState(false);

    function populate(memory: StaffMemory) {
        setCurrent(memory);
        setDraft(memory.text);
        setHold(memory.hold_payment_reminders);
        setConflict(null);
    }

    async function load() {
        setOpen(true);
        setBusy(true);
        setError("");
        try {
            populate(await conversationsApi.staffMemory(convId));
        } catch {
            setError("Couldn't load customer memory. Try again.");
        } finally {
            setBusy(false);
        }
    }

    async function save() {
        if (busy || !current || conflict) return;
        setBusy(true);
        setError("");
        setSaved(false);
        try {
            const result = await conversationsApi.saveStaffMemory(convId, draft, hold, current.version);
            populate(result);
            setSaved(true);
        } catch (e) {
            const info = apiErrorInfo(e);
            const stale = (info.data as {detail?: {current?: StaffMemory}})?.detail?.current;
            if (info.status === 409 && stale) setConflict(stale);
            else setError("Couldn't save the update. Your text is still here.");
        } finally {
            setBusy(false);
        }
    }

    const changed = !!current && (draft.trim() !== current.text || hold !== current.hold_payment_reminders);
    useEffect(() => { onDirtyChange?.(changed); }, [changed, onDirtyChange]);
    return <section className="border-t border-amber-100 pt-2.5">
        <button type="button" onClick={() => { if (open) setOpen(false); else if (changed) setOpen(true); else void load(); }}
            aria-expanded={open} disabled={busy}
            className="flex w-full items-center gap-2 text-left text-[11px] font-semibold text-[#006b60]">
            <Brain size={15} aria-hidden/> Update Neema memory
            {!open && current?.text && <span className="ml-auto text-[10px] font-normal text-[#6b7e64]">{current.at ? timeAgo(current.at) : "Saved"}</span>}
            <ChevronDown size={13} aria-hidden className={`${!open && current?.text ? "" : "ml-auto"} ${open ? "rotate-180" : ""}`}/>
        </button>
        {open && <div className="mt-2 space-y-2 text-[11px]">
            {busy && !current && <p role="status">Loading customer memory…</p>}
            {error && <p role="alert" className="text-rose-700">{error} {!current && <button type="button" onClick={load} className="underline">Retry</button>}</p>}
            {current && <>
                <p className="text-[#506b60]">Save customer-safe facts and the next action for future Neema replies. Avoid private details and payment credentials.</p>
                {current.at && <p className="text-[#6b7e64]">Updated by {current.by_name ?? "Staff"} · {timeAgo(current.at)}</p>}
                {conflict && <div role="alert" className="rounded-lg bg-amber-50 p-2 text-amber-900">
                    <p>A colleague updated the memory while you were editing.</p>
                    <p className="whitespace-pre-wrap break-words">{conflict.text || "Memory cleared"}</p>
                    <p>{conflict.hold_payment_reminders ? "Payment reminders on hold" : "Payment reminders allowed"}</p>
                    <button type="button" onClick={() => populate(conflict)} className="mt-1 underline">Load their update</button>
                    <button type="button" onClick={() => { setCurrent(conflict); setConflict(null); }} className="ml-3 underline">Keep my draft and review</button>
                </div>}
                <textarea value={draft} onChange={e => { setDraft(e.target.value); setSaved(false); }}
                    aria-label="Customer facts for Neema" rows={3} maxLength={MAX}
                    placeholder="E.g. KES 400 refunded on 28 Dec. Second payment still needs checking."
                    className="w-full rounded-lg border border-[#c7ded5] bg-[#f8fcfa] p-2 text-[14px] sm:text-[11px]"/>
                <label className="flex items-center gap-2 text-[#506b60]">
                    <input type="checkbox" checked={hold} onChange={e => { setHold(e.target.checked); setSaved(false); }}/>
                    Hold automatic payment reminders until reviewed
                </label>
                <div className="flex items-center gap-2">
                    <span className="text-[#6b7e64]">{draft.length}/{MAX}</span>
                    {saved && <span role="status" className="text-[#006b60]">Saved for Neema</span>}
                    {changed && <button type="button" disabled={busy} onClick={() => populate(conflict ?? current)} className="ml-auto text-[#506b60] underline">Discard draft</button>}
                    <button type="button" disabled={busy || !changed || !!conflict || (hold && !draft.trim())}
                        onClick={save} className={`${changed ? "" : "ml-auto"} rounded-lg bg-[#007f70] px-3 py-1.5 font-semibold text-white disabled:opacity-40`}>
                        {busy ? "Saving…" : "Save memory"}
                    </button>
                </div>
            </>}
        </div>}
    </section>;
}
