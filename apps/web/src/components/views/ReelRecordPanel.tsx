"use client";

// The publisher's side of a reel (owner, 2026-12-14): on the inbox post card,
// register the reel ONCE — the exact Hub variant(s) it shows and an approved
// description of what the video shows — so every later comment, shared link,
// VID reference and forwarded copy is answered from the record, with today's
// Hub terms and no model re-identifying it.
import * as React from "react";
import { recordsApi, type HubVariantChoice, type ReelRecord } from "@/lib/api";

type Pick = { product: string; variant_sku?: string; label: string; includes: string; start_s?: number; hub?: string };

function errText(e: unknown): string {
    const m = e instanceof Error ? e.message : String(e);
    return m.replace(/^.*?→ \d+: /, "").slice(0, 300);
}

export function ReelRecordLine({ postId, channel }: { postId: string; channel?: string }) {
    const [rec, setRec] = React.useState<ReelRecord | null | undefined>(undefined);
    const [open, setOpen] = React.useState(false);

    const load = React.useCallback(() => {
        recordsApi
            .forPost(postId, channel)
            .then((r) => setRec(r.record))
            .catch(() => setRec(null));
    }, [postId, channel]);
    React.useEffect(load, [load]);

    if (rec === undefined) return null;
    return (
        <div className="mt-1 text-[10px] leading-snug text-[#3a5c28]">
            {rec ? (
                <>
                    <span className="text-[#699a32]">Registered reel </span>
                    <span className="font-mono font-semibold">{rec.code}</span>
                    {rec.verified ? (
                        <span> · verified{rec.verified_by ? ` by ${rec.verified_by}` : ""}</span>
                    ) : (
                        <span className="text-amber-700"> · not approved — Neema does not use it yet</span>
                    )}
                    <div className="text-[#6b7d63]">
                        {rec.products
                            .filter((p) => (p.status ?? "active") === "active")
                            .map((p) => p.product_name + (p.variant_label ? ` — ${p.variant_label}` : ""))
                            .join("; ")}
                    </div>
                </>
            ) : (
                <span className="text-[#6b7d63]">Not registered as one of our reels.</span>
            )}{" "}
            <button
                onClick={() => setOpen((v) => !v)}
                className="font-medium text-[#427425] underline underline-offset-2 hover:text-[#2f5419]"
            >
                {open ? "Close" : rec ? "Correct the record" : "Register this reel"}
            </button>
            {open && (
                <ReelRecordForm
                    postId={postId}
                    channel={channel || "facebook"}
                    existing={rec}
                    onSaved={(r) => {
                        setRec(r);
                        setOpen(false);
                    }}
                />
            )}
        </div>
    );
}

function ReelRecordForm({
    postId,
    channel,
    existing,
    onSaved,
}: {
    postId: string;
    channel: string;
    existing: ReelRecord | null;
    onSaved: (r: ReelRecord) => void;
}) {
    const [file, setFile] = React.useState<File | null>(null);
    const [q, setQ] = React.useState("");
    const [found, setFound] = React.useState<HubVariantChoice[]>([]);
    const [picks, setPicks] = React.useState<Pick[]>(
        (existing?.products || [])
            .filter((p) => (p.status ?? "active") === "active")
            .map((p) => ({
                product: p.product_name,
                variant_sku: p.variant_sku || undefined,
                label: p.product_name + (p.variant_label ? ` — ${p.variant_label}` : ""),
                includes: p.includes || "",
                start_s: p.start_s ?? undefined,
            })),
    );
    const [desc, setDesc] = React.useState(existing?.approved_description || "");
    const [busy, setBusy] = React.useState(false);
    const [note, setNote] = React.useState("");

    const search = async () => {
        if (!q.trim()) return;
        try {
            setFound((await recordsApi.variants(q.trim())).products);
        } catch (e) {
            setNote(errText(e));
        }
    };

    const add = (p: HubVariantChoice, v?: { sku: string; label: string }) => {
        setPicks((xs) => [
            ...xs,
            {
                product: String(p.hub_product_id),
                variant_sku: v?.sku,
                label: p.name + (v ? ` — ${v.label}` : ""),
                // the Hub's own words, prefilled for staff to confirm or edit
                includes: "",
                hub: p.description || "",
            },
        ]);
        setFound([]);
        setQ("");
    };

    const save = async () => {
        setBusy(true);
        setNote("");
        try {
            let code = existing?.code;
            if (!code) {
                if (!file) throw new Error("Choose the reel's video file first.");
                code = (await recordsApi.register(file)).code;
                await recordsApi.publish(code, { platform: channel, post_id: postId });
            }
            if (!picks.length) throw new Error("Pick at least one product variant the reel shows.");
            await recordsApi.link(
                code,
                picks.map((p) => ({
                    product: p.product,
                    variant_sku: p.variant_sku,
                    includes: p.includes || undefined,
                    start_s: p.start_s,
                })),
            );
            onSaved(await recordsApi.approve(code, desc));
        } catch (e) {
            setNote(errText(e));
        }
        setBusy(false);
    };

    const box = "w-full rounded border border-[#cfe0bf] bg-white px-1 py-0.5 text-[10px] text-[#24361a]";
    return (
        <div className="mt-1 space-y-1 rounded border border-[#dbe8cf] bg-[#f7fbf3] p-1.5">
            {!existing && (
                <label className="block">
                    The reel file (its fingerprint becomes its permanent VID)
                    <input type="file" accept="video/*" className={box} onChange={(e) => setFile(e.target.files?.[0] || null)} />
                </label>
            )}
            <div>
                What it shows — the exact Hub variant(s)
                {picks.map((p, i) => (
                    <div key={i} className="mt-0.5 flex items-start gap-1">
                        <div className="flex-1">
                            <div className="font-semibold">{p.label}</div>
                            {p.hub && <div className="text-[#6b7d63]">Hub: {p.hub.slice(0, 160)}</div>}
                            <input
                                className={box}
                                placeholder="What comes with it (not just what is in the shot)"
                                value={p.includes}
                                onChange={(e) =>
                                    setPicks((xs) => xs.map((x, j) => (j === i ? { ...x, includes: e.target.value } : x)))
                                }
                            />
                            {picks.length > 1 && (
                                <input
                                    className={box}
                                    type="number"
                                    min={0}
                                    placeholder="Seconds into the reel where it appears"
                                    value={p.start_s ?? ""}
                                    onChange={(e) =>
                                        setPicks((xs) =>
                                            xs.map((x, j) =>
                                                j === i ? { ...x, start_s: e.target.value === "" ? undefined : Number(e.target.value) } : x,
                                            ),
                                        )
                                    }
                                />
                            )}
                        </div>
                        <button className="text-red-700" onClick={() => setPicks((xs) => xs.filter((_, j) => j !== i))}>
                            remove
                        </button>
                    </div>
                ))}
                <div className="mt-0.5 flex gap-1">
                    <input
                        className={box}
                        placeholder="Search the Hub: tray, cassock…"
                        value={q}
                        onChange={(e) => setQ(e.target.value)}
                        onKeyDown={(e) => e.key === "Enter" && search()}
                    />
                    <button className="underline" onClick={search}>
                        find
                    </button>
                </div>
                {found.map((p) => (
                    <div key={String(p.hub_product_id)} className="mt-0.5">
                        <span className="font-semibold">{p.name}</span>{" "}
                        {p.variants.length ? (
                            p.variants.map((v) => (
                                <button key={v.sku} className="mr-1 underline" onClick={() => add(p, v)}>
                                    {v.label}
                                    {!v.in_stock && " (out)"}
                                </button>
                            ))
                        ) : (
                            <button className="underline" onClick={() => add(p)}>
                                add
                            </button>
                        )}
                    </div>
                ))}
            </div>
            <label className="block">
                Approved description of what the video SHOWS
                <textarea className={box} rows={2} value={desc} onChange={(e) => setDesc(e.target.value)} />
            </label>
            <div className="text-[#6b7d63]">
                Prices, offers and delivery are never taken from the reel: Neema reads today&apos;s Hub price,
                the approved campaigns and the customer&apos;s own quote.
            </div>
            <button
                disabled={busy}
                onClick={save}
                className="rounded bg-[#427425] px-2 py-0.5 font-medium text-white disabled:opacity-50"
            >
                {busy ? "Saving…" : "Save and approve"}
            </button>
            {note && <div className="text-red-700">{note}</div>}
        </div>
    );
}
