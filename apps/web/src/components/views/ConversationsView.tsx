import React, { useState, useRef, useEffect, useLayoutEffect, useCallback, useMemo } from "react";
import type { ReactNode } from "react";
import { createPortal } from "react-dom";
import { ReelRecordLine } from "./ReelRecordPanel";
import { Activity, ArrowUpRight, CornerUpLeft, Hand, MessageCircle, MoreHorizontal, Package, Pause, Play, Sparkles, StickyNote, UserRound, UsersRound } from "lucide-react";
import type { CustomerGlance, PaymentEvidence } from "@/lib/api";
import { withLeadStage } from "@/lib/customerFacts";
import { useMaxWidth } from "@/hooks/useIsMobile";
import { PrivateCommentReply } from "./PrivateCommentReply";
import { albumLayout, albumStep, ALBUM_ROW_PX } from "@/lib/albumLayout";
import { ContactConfirmations, useContactConfirmations } from "./ContactConfirmations";
import { SunriseTabs, InboxHealth, SalesSummary, ChannelIcon, CustomerFacts, ThreadIdentity, PaymentList, PaymentReview, PaymentHistoryCard, PaidReceipt, paymentKey, paymentMatches, paymentOrder, matchesPaymentSelection, selectedPaymentReport, InboxReviewSheet, PurchaseHistory, PurchaseHistorySheet, usePurchaseHistory, purchaseCount, InboxSearch, PhoneInboxIcon, OwnerFilters, usePayments, type Owner, type Queue } from "./SunriseInbox";
import { CustomerJourney, ThreadPayments } from "./CustomerJourney";
import { AssignTeammateSheet, DeliveryDecision, QueueActivitySheet } from "./InboxWorkspaceCards";
import { threadEvidence } from "@/lib/customerJourney";
import sunrise from "./SunriseInbox.module.css";
import { Avatar } from "@/components/ui/Avatar";
import {
    ChannelBadge,
    RoleBadge,
} from "@/components/ui/Badges";
import { Btn } from "@/components/ui/Btn";
import { Modal } from "@/components/ui/Modal";
import { TextareaField, InputField } from "@/components/ui/FormFields";
import { Toggle } from "@/components/ui/Layout";
import { timeAgo, formatPhone, displayName, dayLabel, dayKey, clockTime } from "@/lib/utils";
import { formatWa } from "@/lib/waText";
import { CHANNEL_CONFIG, ALL_CHANNELS } from "@/lib/channels";
import { conversationsApi, mapConversation, profileApi, whatsappApi, type ApiActivityEvent, type WorkspaceHold, type WorkspaceQuote, type PostIdentity } from "@/lib/api";
import { useCallPresence } from "@/lib/callContext";
import type { Inbox } from "@/hooks/useInbox";
import { useConversationEvents, buildSystemEventFromWs } from "@/lib/websocket";
import { AnswerViaNeemaBox, AskNeemaBox, ContactWorkspaceHeading, CustomerSidebar } from "@/components/ui/CustomerSidebar";
import type {
    Conversation,
    Message,
    MessagesMap,
    Agent,
    Order,
    Channel,
    SharedViewProps,
    OpenChatRequest,
} from "@/types";
import { useSession } from "next-auth/react";
import { CALL_ICON_PATH } from "@/lib/callStatus";
import { TemplateBubble } from "./TemplateBubble";
import { templateSummary, templatePreview, viewForRow, outreachBadge, CUSTOMER_STATE_WORD } from "@/lib/messageKinds";
import { mergeThread, retireOptimistic } from "@/lib/thread";
import { commitOlderPage, pagingBoundary, reopenThread } from "@/lib/thread";
import { LatestRead, ThreadEpochs } from "@/lib/inboxLists";
import { CallCard } from "@/components/views/CallCard";
import { useQueryClient } from "@tanstack/react-query";
import { ConversationCallButton, ConversationCallHistory, ConversationCallHistoryEntry, invalidateConversationCallHistory, useConversationHasCalls } from "./ConversationCallHistory";
import type { ApiCall } from "@/lib/api";
import { VoiceNoteText } from "@/components/ui/VoiceNoteText";
import { nearestCallId, mediaKey } from "@/lib/callCard";
import { MessageKindCard, MessageKindPill } from "@/components/ui/MessageKindCard";
import { EmojiPicker } from "@/components/views/composer/EmojiPicker";
import { FlagCard } from "@/components/ui/FlagCard";
import { ThreadNoteDock } from "@/components/ui/ThreadNoteDock";
import { useVoiceRecorder, voiceSupported, VoiceBar } from "@/components/views/composer/VoiceRecorder";
import { AttachMenu, ToolsMenu, useEnterSends, insertAtCursor, type AttachKind } from "@/components/views/composer/ComposerMenus";

// ── NoChatPane ────────────────────────────────────────────────────────────────
// "Open chat" / "Message" for a caller who has only ever CALLED: there is no
// WhatsApp conversation yet (nobody has messaged either way), so rather than a
// dead click the thread pane says so and offers what WhatsApp allows — call
// them back, or open the chat with the approved template. A suggested
// follow-up from the call is kept here to copy once the chat exists.
function NoChatPane({ waId, name, prefill, onBack, onToast }: {
    waId: string; name: string | null; prefill: string | null;
    onBack: () => void; onToast: (msg: string, type?: "success" | "error" | "warning") => void;
}) {
    const presence = useCallPresence();
    const [sending, setSending] = useState(false);
    const [sent, setSent] = useState(false);
    const who = (name || "").trim() || formatPhone(waId) || `+${waId}`;
    const first = (name || "").trim().split(/\s+/)[0] || who;
    const busy = !!presence?.busy;
    const onThisCall = busy && presence?.waId === waId;
    const callBack = async () => {
        if (!presence) return onToast("Calling unavailable", "error");
        const r = await presence.initiateCall(waId, name);
        if (!r.ok) onToast(r.error || "Couldn't place the call", "error");
    };
    const sendTemplate = async () => {
        setSending(true);
        try {
            await whatsappApi.invite(waId, name || "");
            setSent(true);
            onToast(`Template sent — ${first}'s chat opens when it lands`);
        } catch {
            onToast("Couldn't send the template — try again", "error");
        } finally { setSending(false); }
    };
    return (
        <div className="flex-1 flex items-center justify-center px-5 py-8 overflow-y-auto" style={{ backgroundColor: "#f5f7f2" }}>
            <div role="status" className="w-full max-w-sm rounded-2xl border bg-white px-5 py-5 text-center" style={{ borderColor: "#e2e8e0" }}>
                <div className="mx-auto w-11 h-11 rounded-full flex items-center justify-center" style={{ backgroundColor: "#e7f6ec", color: "#128C4B" }}>
                    <svg width={20} height={20} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                        <path d={CALL_ICON_PATH.live} />
                    </svg>
                </div>
                <h2 className="mt-3 text-[11px] font-semibold" style={{ color: "#1c2917" }}>No chat with {who} yet</h2>
                <p className="mt-1 text-xs leading-relaxed" style={{ color: "#57534e" }}>
                    {first} has called but never messaged, so there&apos;s no WhatsApp conversation to open.
                    WhatsApp lets a business start one only with an approved template.
                </p>
                {prefill && (
                    <div className="mt-3 rounded-lg px-3 py-2 text-left" style={{ backgroundColor: "#f3f8f1" }}>
                        <div className="text-[10px] font-semibold uppercase tracking-wider" style={{ color: "#128C4B" }}>Suggested follow-up</div>
                        <p className="mt-0.5 text-xs leading-relaxed whitespace-pre-wrap" style={{ color: "#334155" }}>{prefill}</p>
                        <button type="button" className="mt-1 h-9 text-xs font-semibold underline" style={{ color: "#128C4B" }}
                            onClick={() => navigator.clipboard?.writeText(prefill).then(
                                () => onToast("Copied — paste it once the chat opens"),
                                () => onToast("Couldn't copy", "error"))}>
                            Copy
                        </button>
                    </div>
                )}
                <div className="mt-4 flex flex-col gap-2">
                    <button type="button" onClick={callBack} disabled={busy}
                        className="h-11 rounded-lg text-xs font-semibold text-white inline-flex items-center justify-center gap-1.5 disabled:opacity-60"
                        style={{ backgroundColor: "#008069" }}>
                        {onThisCall ? "On a call with them" : busy ? "On another call" : `Call ${first} back`}
                    </button>
                    <button type="button" onClick={sendTemplate} disabled={sending || sent}
                        className="h-11 rounded-lg text-xs font-semibold disabled:opacity-60"
                        style={{ backgroundColor: "#eef2e8", color: "#3d5a30", border: "1px solid #cee6b2" }}>
                        {sent ? "Template sent" : sending ? "Sending…" : "Send WhatsApp template"}
                    </button>
                    <button type="button" onClick={onBack} className="h-11 rounded-lg text-xs font-semibold" style={{ color: "#57534e" }}>
                        Back to conversations
                    </button>
                </div>
            </div>
        </div>
    );
}

function ContactWorkspaceDrawer({ activeTab, close, children }: {
    activeTab: "profile" | "insights" | "activity" | "lead-score"; close: () => void; children: ReactNode;
}) {
    const dialog = useRef<HTMLDialogElement>(null);
    const scroller = useRef<HTMLDivElement>(null);
    const currentTab = useRef(activeTab);
    const covering = useCallPresence()?.covering ?? false;

    useLayoutEffect(() => {
        const element = dialog.current;
        if (!element || covering) return;
        element.showModal();
        return () => element.close();
    }, [covering]);

    useLayoutEffect(() => {
        const scroll = scroller.current;
        const identity = scroll?.querySelector<HTMLElement>("[data-workspace-identity]");
        if (!scroll || !identity || covering) return;
        const update = () => scroll.style.setProperty("--workspace-identity-height", `${identity.offsetHeight}px`);
        update();
        const observer = new ResizeObserver(update);
        observer.observe(identity);
        return () => observer.disconnect();
    }, [covering]);

    useLayoutEffect(() => {
        if (covering) return;
        const changed = currentTab.current !== activeTab;
        currentTab.current = activeTab;
        if (!changed && activeTab === "profile") return;
        const scroll = scroller.current;
        const identity = scroll?.querySelector<HTMLElement>("[data-workspace-identity]");
        const anchor = scroll?.querySelector("[data-workspace-tabs-anchor]");
        if (scroll && identity && anchor) {
            scroll.scrollTop += anchor.getBoundingClientRect().top - scroll.getBoundingClientRect().top - identity.offsetHeight;
        }
    }, [activeTab, covering]);

    return <dialog ref={dialog} className={sunrise.workspaceDrawer} aria-label="Contact workspace"
        onCancel={event => { event.preventDefault(); close(); }}
        onClick={event => { if (event.target === event.currentTarget) close(); }}>
        <section className={sunrise.workspaceDrawerPane}>
            <div ref={scroller} className={sunrise.workspaceDrawerScroll} data-workspace-scroll>
                {children}
            </div>
        </section>
    </dialog>;
}

// ── AudioBubble ───────────────────────────────────────────────────────────────
// An audio player with the words under it.
// Inbound voice notes (customers): the transcript shows under the player —
// in English when the note was in another language ("Translated from Swahili",
// with the verbatim original one tap away), or verbatim when it was English.
// While it is being transcribed the bubble says so; when it could not be
// (silence, budget, a refused file) it says WHY, so the team never guesses.
// Outbound audio (TTS replies) keeps the collapsible transcript + cart text.
function AudioBubble({
    src,
    transcription,
    cartText,
    isInbound,
    status,
    note,
    translation,
    translatedFrom,
}: {
    src: string;
    transcription: string | null;
    cartText: string | null;
    isInbound: boolean;
    status?: string | null;
    note?: string | null;
    translation?: string | null;
    translatedFrom?: string | null;
}) {
    const [open, setOpen] = React.useState(false);
    const hasTranscript   = !!transcription;

    if (isInbound) {
        return (
            <div className="flex flex-col gap-1 w-full min-w-[220px]">
                <audio src={src} controls className="w-full" style={{ minWidth: 220 }} />
                <VoiceNoteText status={status} note={note} transcription={transcription}
                    translation={translation} translatedFrom={translatedFrom} />
            </div>
        );
    }

    return (
        <div className="flex flex-col gap-1 w-full min-w-[220px]">
            <audio src={src} controls className="w-full" style={{ minWidth: 220 }} />

            {hasTranscript && (
                <button
                    onClick={() => setOpen((o) => !o)}
                    className={[
                        "flex items-center gap-1.5 text-[10px] font-medium",
                        "transition-colors w-fit rounded-full px-2 py-0.5",
                        "text-white/70 hover:text-white bg-white/15",
                    ].join(" ")}
                >
                    <svg className="w-3 h-3 flex-shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
                            d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414A1 1 0 0119 9.414V19a2 2 0 01-2 2z" />
                    </svg>
                    {open ? "Hide transcript" : "Show transcript"}
                    <span style={{ display: "inline-block", transform: open ? "rotate(180deg)" : "rotate(0deg)", transition: "transform 0.15s" }}>▾</span>
                </button>
            )}

            {open && transcription && (
                <p className="text-[10px] leading-relaxed px-1 whitespace-pre-wrap text-white/80">
                    {transcription}
                </p>
            )}

            {cartText && (
                <div className="text-[10px] px-2 py-1.5 rounded-lg bg-white/20 font-medium whitespace-pre-wrap leading-relaxed">
                    {cartText}
                </div>
            )}
        </div>
    );
}

// ── Lightbox ──────────────────────────────────────────────────────────────────
// A full-screen in-app viewer so the agent sees a shared photo, or plays a reel,
// WITHOUT leaving to Facebook/WhatsApp. Click the backdrop or ✕ to close.
function Lightbox({
    src,
    kind,
    onClose,
}: {
    src: string;
    kind: "image" | "video";
    onClose: () => void;
}) {
    return (
        <div
            onClick={onClose}
            className="fixed inset-0 z-[200] bg-black/85 flex items-center justify-center p-4"
        >
            <button
                onClick={onClose}
                className="absolute top-4 right-5 text-white/80 hover:text-white text-3xl leading-none"
                aria-label="Close"
            >
                ✕
            </button>
            {kind === "video" ? (
                <video
                    src={src}
                    controls
                    autoPlay
                    onClick={(e) => e.stopPropagation()}
                    className="max-w-full max-h-[90vh] rounded-lg shadow-2xl"
                />
            ) : (
                // eslint-disable-next-line @next/next/no-img-element
                <img
                    src={src}
                    alt=""
                    onClick={(e) => e.stopPropagation()}
                    className="max-w-full max-h-[90vh] rounded-lg object-contain shadow-2xl"
                />
            )}
        </div>
    );
}

// ── Album (WhatsApp-style) ───────────────────────────────────────────────────
// Consecutive images from the same side collapse into ONE collage bubble;
// clicking any cell opens the sequential viewer with ‹ › navigation.

type AlbumItem = { src: string; caption: string | null };

function AlbumGrid({ items, onOpen }: { items: AlbumItem[]; onOpen: (index: number) => void }) {
    // The collage shapes are the owner's (lib/albumLayout): a pair, one tall
    // with two stacked, a staggered mosaic. Every tile is its own photo.
    const layout = albumLayout(items.length);
    return (
        <div
            className="grid grid-cols-2 gap-1 w-64 max-w-full"
            style={{ gridTemplateRows: `repeat(${layout.rows}, ${ALBUM_ROW_PX}px)` }}
        >
            {layout.cells.map((c, tile) => {
                const it = items[c.index];
                const last = tile === layout.cells.length - 1;
                return (
                    <button
                        key={c.index}
                        type="button"
                        onClick={() => onOpen(c.index)}
                        aria-label={`Open photo ${c.index + 1} of ${items.length}`}
                        className="relative block overflow-hidden rounded-lg"
                        style={{ gridColumn: c.column, gridRow: c.row }}
                    >
                        {/* eslint-disable-next-line @next/next/no-img-element */}
                        <img src={it.src} alt={it.caption || `photo ${c.index + 1}`}
                             className="w-full h-full object-cover cursor-zoom-in" />
                        {last && layout.extra > 0 && (
                            <span className="absolute inset-0 bg-black/55 flex items-center justify-center text-white text-xl font-semibold">
                                +{layout.extra}
                            </span>
                        )}
                    </button>
                );
            })}
        </div>
    );
}

function AlbumViewer({ items, start, onClose }: {
    items: AlbumItem[]; start: number; onClose: () => void;
}) {
    const [i, setI] = React.useState(start);
    const prev = React.useCallback(() => setI((v) => albumStep(v, items.length, -1)), [items.length]);
    const next = React.useCallback(() => setI((v) => albumStep(v, items.length, 1)), [items.length]);
    React.useEffect(() => {
        const onKey = (e: KeyboardEvent) => {
            if (e.key === "Escape") onClose();
            else if (e.key === "ArrowLeft") prev();
            else if (e.key === "ArrowRight") next();
        };
        window.addEventListener("keydown", onKey);
        return () => window.removeEventListener("keydown", onKey);
    }, [onClose, prev, next]);
    const cur = items[i];
    if (!cur) return null;
    return (
        <div onClick={onClose} className="fixed inset-0 z-[200] bg-black/90 flex flex-col items-center justify-center p-4"
             role="dialog" aria-modal="true" aria-label={`Photo ${i + 1} of ${items.length}`}>
            <button onClick={onClose} aria-label="Close"
                    className="absolute top-4 right-5 text-white/80 hover:text-white text-3xl leading-none">✕</button>
            <span className="absolute top-5 left-1/2 -translate-x-1/2 text-white/70 text-[10px]">{i + 1} / {items.length}</span>
            {items.length > 1 && (
                <button aria-label="Previous"
                        onClick={(e) => { e.stopPropagation(); prev(); }}
                        className="absolute left-3 top-1/2 -translate-y-1/2 text-white/70 hover:text-white text-4xl px-2">‹</button>
            )}
            {/* Keyed by the photo, so each one grows into the space as it opens
                and as Next / Previous brings the following one in. */}
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img key={i} src={cur.src} alt={cur.caption || ""} onClick={(e) => e.stopPropagation()}
                 className="album-zoom max-w-full max-h-[82vh] rounded-lg object-contain shadow-2xl" />
            {items.length > 1 && (
                <button aria-label="Next"
                        onClick={(e) => { e.stopPropagation(); next(); }}
                        className="absolute right-3 top-1/2 -translate-y-1/2 text-white/70 hover:text-white text-4xl px-2">›</button>
            )}
            {cur.caption && (
                <p onClick={(e) => e.stopPropagation()}
                   className="mt-3 max-w-2xl text-center text-white/90 text-[10px]">{cur.caption}</p>
            )}
            {items.length > 1 && (
                // The set, small, so any photo is one tap away without closing.
                <div onClick={(e) => e.stopPropagation()}
                     className="mt-3 flex max-w-full gap-1.5 overflow-x-auto px-1 pb-1">
                    {items.map((it, n) => (
                        <button key={n} type="button" onClick={() => setI(n)}
                                aria-label={`Photo ${n + 1}`} aria-current={n === i}
                                className={`h-12 w-12 shrink-0 overflow-hidden rounded-md border-2 ${n === i ? "border-white" : "border-transparent opacity-60 hover:opacity-100"}`}>
                            {/* eslint-disable-next-line @next/next/no-img-element */}
                            <img src={it.src} alt="" className="h-full w-full object-cover" />
                        </button>
                    ))}
                </div>
            )}
        </div>
    );
}

// ── CommentContextCard ────────────────────────────────────────────────────────
// What Neema reads a post as — the product every comment under it is priced
// from — and WHY, with a one-tap correction (owner, 2026-10-21: the cope post
// was sold as the $15 Bib for days and nobody could see why). One read per
// post, shared by every card on screen.
const postIdentityCache = new Map<string, Promise<PostIdentity | null>>();

function PostIdentityLine({ postId, channel }: { postId: string; channel?: string }) {
    const key = `${channel || "facebook"}:${postId}`;
    const [ident, setIdent] = React.useState<PostIdentity | null | undefined>(undefined);
    const [busy, setBusy] = React.useState(false);
    const [note, setNote] = React.useState("");

    React.useEffect(() => {
        let alive = true;
        let p = postIdentityCache.get(key);
        if (!p) {
            p = conversationsApi.postIdentity(postId, channel).catch(() => null);
            postIdentityCache.set(key, p);
        }
        p.then((v) => {
            if (alive) setIdent(v);
        });
        return () => {
            alive = false;
        };
    }, [key, postId, channel]);

    const change = async () => {
        const answer = window.prompt(
            "Which product is this post? Type its name, alias or slug — every comment under it will be priced from it.",
            ident?.product || "",
        );
        if (!answer || !answer.trim()) return;
        setBusy(true);
        setNote("");
        try {
            const r = await conversationsApi.setPostIdentity(postId, answer.trim(), channel);
            const next: PostIdentity = {
                post_id: postId,
                channel: channel || "facebook",
                product: r.product,
                slug: r.slug,
                source: "team",
                trusted: true,
                evidence: "set by you",
            };
            postIdentityCache.set(key, Promise.resolve(next));
            setIdent(next);
        } catch (e) {
            const detail = (e as { body?: { detail?: unknown } })?.body?.detail;
            const could =
                detail && typeof detail === "object" && Array.isArray((detail as { could_be?: unknown }).could_be)
                    ? ((detail as { could_be: string[] }).could_be)
                    : [];
            setNote(
                could.length
                    ? `"${answer.trim()}" fits several products: ${could.join(", ")}. Type the exact one.`
                    : `No product matches "${answer.trim()}".`,
            );
        }
        setBusy(false);
    };

    if (!postId || ident === undefined) return null;
    const lead = ident?.product && ident.trusted === false;
    return (
        <div className="mt-1.5 text-[10px] leading-snug text-[#3a5c28]">
            {ident?.product ? (
                <>
                    <span className="text-[#699a32]">Neema reads this as </span>
                    <span className="font-semibold">{ident.product}</span>
                    {lead && <span className="text-amber-700"> · a lead, not confirmed</span>}
                    {ident.evidence && <div className="text-[#6b7d63]">{ident.evidence}</div>}
                </>
            ) : (
                <span className="text-[#6b7d63]">Neema hasn&apos;t identified this post&apos;s product yet.</span>
            )}{" "}
            <button
                onClick={change}
                disabled={busy}
                className="font-medium text-[#427425] underline underline-offset-2 hover:text-[#2f5419] disabled:opacity-50"
            >
                {busy ? "Saving…" : ident?.product ? "Change" : "Set product"}
            </button>
            {note && <div className="text-red-700 mt-0.5">{note}</div>}
        </div>
    );
}

// One read per post however many of its comments are on screen.
const postMediaCache = new Map<string, Promise<{ thumb: string; media_type: string; has_video: boolean; permalink: string }>>();
function postMediaFresh(postId: string, channel?: string) {
    const key = `${channel || "facebook"}:${postId}`;
    let hit = postMediaCache.get(key);
    if (!hit) {
        hit = conversationsApi.postMedia(postId, channel);
        postMediaCache.set(key, hit);
        // A failure is not remembered: the next card to ask tries again.
        hit.catch(() => postMediaCache.delete(key));
    }
    return hit;
}

// A Facebook/Instagram comment is a reply to one of our posts — but the comment
// text alone ("how much?") is meaningless without it. This card shows WHAT the
// comment is on: a big poster of the post/reel that PLAYS INLINE (video source
// fetched on demand) or opens a photo lightbox — so the agent sees the reel and
// responds without ever leaving for Facebook.
function CommentContextCard({
    ctx,
    isInbound,
    channel,
    heading,
}: {
    ctx: {
        post_id?: string;
        title?: string;
        permalink?: string;
        thumb?: string;
        media_type?: string;
        has_video?: boolean;
    };
    isInbound: boolean;
    // The post lives on the channel that owns the comment — Instagram media and
    // Facebook posts are read differently, so playback needs to say which.
    channel?: string;
    // Shown once above a run of comments on the same post, Facebook-style.
    heading?: string;
}) {
    const title = (ctx.title || "").trim() || "a post";
    const postId = ctx.post_id || "";

    // The picture stored with the comment is a signed Meta link, and it
    // expires: an older comment's card showed words and no picture, and the
    // team had to leave for Facebook to see what was being asked about
    // (owner, 2026-12-04). When there is no picture, or the stored one no
    // longer loads, the post is read again for one that works now.
    const [fresh, setFresh] = React.useState<
        { thumb: string; media_type: string; has_video: boolean; permalink: string } | null
    >(null);
    const [refetch, setRefetch] = React.useState<"idle" | "loading" | "done">("idle");
    const [thumbOk, setThumbOk] = React.useState(true);
    const refreshPicture = React.useCallback(() => {
        if (!postId) return;
        setRefetch(prev => {
            if (prev !== "idle") return prev;
            postMediaFresh(postId, channel)
                .then(m => { setFresh(m); setThumbOk(true); })
                .catch(() => {})
                .finally(() => setRefetch("done"));
            return "loading";
        });
    }, [postId, channel]);

    const permalink = ctx.permalink || fresh?.permalink || "";
    const thumb = fresh?.thumb || ctx.thumb || "";
    const mediaType = ctx.media_type ?? (fresh?.media_type || undefined);
    // Unknown media_type (old rows) → still try to play; the endpoint 404s for a photo.
    const maybeVideo = ctx.has_video === true || fresh?.has_video === true
        || mediaType === "video" || mediaType === undefined;

    const [videoUrl, setVideoUrl] = React.useState<string | null>(null);
    const [lightbox, setLightbox] = React.useState<{ src: string; kind: "image" | "video" } | null>(null);
    const [loading, setLoading] = React.useState(false);

    const openMedia = async () => {
        if (videoUrl || loading) return;
        if (postId && maybeVideo) {
            setLoading(true);
            try {
                const { video_url } = await conversationsApi.postVideo(postId, channel);
                setLoading(false);
                if (video_url) {
                    setVideoUrl(video_url);
                    return;
                }
            } catch {
                setLoading(false); // not a video → fall through to the photo lightbox
            }
        }
        if (thumb) setLightbox({ src: thumb, kind: "image" });
        else if (permalink) window.open(permalink, "_blank");
    };

    const showPreview = thumb && thumbOk;

    // No picture came with the comment at all: ask for one straight away.
    React.useEffect(() => {
        if (!ctx.thumb) refreshPicture();
    }, [ctx.thumb, refreshPicture]);

    return (
        <div
            className={[
                "rounded-lg p-2",
                isInbound ? "bg-[#f0f4ec] border border-[#dde8d5]" : "bg-white/15 border border-white/20",
            ].join(" ")}
        >
            <div
                className={[
                    "text-[10px] font-semibold uppercase tracking-wide leading-none mb-1",
                    isInbound ? "text-[#699a32]" : "text-white/70",
                ].join(" ")}
            >
                {heading || "Commented on your post"}
            </div>
            <div
                className={[
                    "text-[10px] leading-snug line-clamp-2 mb-1.5",
                    isInbound ? "text-[#3a5c28]" : "text-white/90",
                ].join(" ")}
                title={title}
            >
                {title}
            </div>

            {videoUrl ? (
                <video src={videoUrl} controls autoPlay className="w-full max-w-[260px] rounded-lg border border-black/10" />
            ) : showPreview ? (
                <button
                    onClick={openMedia}
                    className="relative block w-full max-w-[260px] rounded-lg overflow-hidden group"
                    aria-label={maybeVideo ? "Play reel" : "View post"}
                >
                    {/* eslint-disable-next-line @next/next/no-img-element */}
                    <img
                        src={thumb}
                        alt=""
                        className="w-full aspect-video object-cover"
                        onError={() => {
                            // The stored link has expired: fetch a fresh one once.
                            // A fresh one that fails too is a post with no picture.
                            setThumbOk(false);
                            if (!fresh) refreshPicture();
                        }}
                    />
                    <span className="absolute inset-0 flex items-center justify-center bg-black/20 group-hover:bg-black/30 transition-colors">
                        <span className="w-10 h-10 rounded-full bg-white/90 flex items-center justify-center shadow">
                            {loading ? (
                                <span className="w-4 h-4 border-2 border-[#427425] border-t-transparent rounded-full animate-spin" />
                            ) : maybeVideo ? (
                                // play triangle
                                <svg className="w-5 h-5 text-[#1c2917] ml-0.5" viewBox="0 0 24 24" fill="currentColor">
                                    <path d="M8 5v14l11-7z" />
                                </svg>
                            ) : (
                                // expand
                                <svg className="w-4 h-4 text-[#1c2917]" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
                                        d="M4 8V4m0 0h4M4 4l5 5m11-1V4m0 0h-4m4 0l-5 5M4 16v4m0 0h4m-4 0l5-5m11 5l-5-5m5 5v-4m0 4h-4" />
                                </svg>
                            )}
                        </span>
                    </span>
                </button>
            ) : refetch === "loading" ? (
                <div className="w-full max-w-[260px] aspect-video rounded-lg bg-black/5 flex items-center justify-center"
                    role="status" aria-label="Loading the post's picture">
                    <span className="w-4 h-4 border-2 border-[#427425] border-t-transparent rounded-full animate-spin" />
                </div>
            ) : postId && maybeVideo ? (
                // No picture to show, but a reel can still be played here.
                <button
                    onClick={openMedia}
                    className={[
                        "inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[10px] font-medium",
                        isInbound ? "bg-white border border-[#dde8d5] text-[#3a5c28] hover:bg-[#f7faf4]"
                                  : "bg-white/20 text-white hover:bg-white/30",
                    ].join(" ")}
                >
                    {loading ? "Opening…" : "▶ Play the video here"}
                </button>
            ) : null}

            {permalink && (
                <a
                    href={permalink}
                    target="_blank"
                    rel="noopener noreferrer"
                    className={[
                        "inline-flex items-center gap-1 mt-1.5 text-[10px] font-medium",
                        isInbound ? "text-[#699a32] hover:text-[#427425]" : "text-white/70 hover:text-white",
                    ].join(" ")}
                >
                    View on Facebook
                    <svg className="w-2.5 h-2.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
                            d="M10 6H6a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-4M14 4h6m0 0v6m0-6L10 14" />
                    </svg>
                </a>
            )}

            {isInbound && postId && <PostIdentityLine postId={postId} channel={channel} />}
            {isInbound && postId && <ReelRecordLine postId={postId} channel={channel} />}

            {lightbox && (
                <Lightbox src={lightbox.src} kind={lightbox.kind} onClose={() => setLightbox(null)} />
            )}
        </div>
    );
}

// ── ImageBubble ───────────────────────────────────────────────────────────────
// Renders an inbound customer image with:
//   - Clickable thumbnail (opens full-size in new tab)
//   - Collapsible "Image analysis" toggle — GPT-4o description stored in
//     msg.media_caption, shown exactly like the audio transcript toggle
//   - Customer caption text (msg.text) below the image, if provided
// ── Unrecoverable / expired media placeholder ────────────────────────────────
// Meta serves inbound attachments as signed CDN links that expire, so an older
// photo can silently render as an empty bubble — the operator is left asking
// "what did they even send?". Show it plainly, and offer one click to fetch the
// original back from Meta.
function MediaFallback({
    kind,
    messageId,
    isInbound,
    onRecovered,
}: {
    kind: "image" | "video";
    messageId?: string;
    isInbound: boolean;
    onRecovered: (url: string) => void;
}) {
    const [state, setState] = React.useState<"idle" | "loading" | "gone">("idle");
    const label = kind === "video" ? "Video" : "Photo";

    const recover = async () => {
        if (!messageId) return;
        setState("loading");
        try {
            const res = await conversationsApi.recoverMedia(messageId);
            if (res?.media_url) onRecovered(res.media_url);
            else setState("gone");
        } catch {
            setState("gone");
        }
    };

    return (
        <div className={[
            "flex flex-col gap-1 rounded-xl border border-dashed px-3 py-3 w-56",
            isInbound ? "border-black/15 bg-black/[0.03]" : "border-white/30 bg-white/10",
        ].join(" ")}>
            <span className="text-xs font-medium">
                {kind === "video" ? "🎬" : "📷"} {label} sent
            </span>
            <span className={["text-[10px] leading-snug",
                isInbound ? "text-black/50" : "text-white/70"].join(" ")}>
                {state === "gone"
                    ? "Meta no longer has this file — ask the customer to resend."
                    : "Preview link expired."}
            </span>
            {messageId && state !== "gone" && (
                <button
                    type="button"
                    onClick={recover}
                    disabled={state === "loading"}
                    className={[
                        "mt-0.5 w-fit rounded-full px-2 py-0.5 text-[10px] font-medium",
                        isInbound
                            ? "bg-[#f0f9e8] text-[#427425] hover:bg-[#e2f2d3]"
                            : "bg-white/20 text-white hover:bg-white/30",
                        state === "loading" ? "opacity-60" : "",
                    ].join(" ")}
                >
                    {state === "loading" ? "Fetching…" : "Recover from Meta"}
                </button>
            )}
        </div>
    );
}

// ── DocumentBubble ────────────────────────────────────────────────────────────
// A shared document drawn the way WhatsApp draws it (owner, 2026-10-27): the
// top of its first page, a type badge, the name on up to two lines and
// "236 pages · 772 KB · pdf", with a download button. The picture and the
// numbers come from the document's own signed link + /preview and /info
// (services/doc_preview); a file we can't preview — or one that isn't in our
// store — is still a clean card with what we do know.
const DOC_BADGE: Record<string, { bg: string; label: string }> = {
    pdf: { bg: "#e5252a", label: "PDF" },
    doc: { bg: "#2b579a", label: "DOC" }, docx: { bg: "#2b579a", label: "DOC" },
    xls: { bg: "#217346", label: "XLS" }, xlsx: { bg: "#217346", label: "XLS" }, csv: { bg: "#217346", label: "CSV" },
    ppt: { bg: "#d24726", label: "PPT" }, pptx: { bg: "#d24726", label: "PPT" },
};

function docSubUrl(url: string, sub: "info" | "preview"): string | null {
    // Only our own media store answers /info and /preview.
    const [path, query] = url.split("?", 2);
    if (!/\/api\/admin\/media\/[^/]+$/.test(path)) return null;
    return `${path}/${sub}${query ? `?${query}` : ""}`;
}

function formatBytes(n: number): string {
    if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
    if (n >= 1024) return `${Math.round(n / 1024)} KB`;
    return `${n} B`;
}

function DocumentBubble({ url, name, mime }: { url: string; name: string; mime: string | null }) {
    const [info, setInfo] = React.useState<{ ext: string; bytes: number; pages: number | null; preview: boolean } | null>(null);
    const [noPicture, setNoPicture] = React.useState(false);
    const infoUrl = docSubUrl(url, "info");
    const previewUrl = docSubUrl(url, "preview");
    React.useEffect(() => {
        if (!infoUrl) return;
        let live = true;
        fetch(infoUrl).then((r) => (r.ok ? r.json() : null)).then((d) => { if (live && d) setInfo(d); })
            .catch(() => {});
        return () => { live = false; };
    }, [infoUrl]);

    const fileName = (name || "").trim() || decodeURIComponent(url.split("?")[0].split("/").pop() || "") || "Document";
    const ext = (info?.ext || fileName.split(".").pop() || (mime || "").split("/").pop() || "").toLowerCase().slice(0, 5);
    const badge = DOC_BADGE[ext] ?? { bg: "#64748b", label: (ext || "FILE").toUpperCase().slice(0, 4) };
    const details = [
        info?.pages ? `${info.pages} page${info.pages === 1 ? "" : "s"}` : null,
        info ? formatBytes(info.bytes) : null,
        ext || null,
    ].filter(Boolean).join(" · ");
    // The picture doesn't wait on /info (a cross-site fetch can be refused
    // where an <img> is not): a PDF from our store tries it, and a 404 hides it.
    const showPicture = !!previewUrl && ext === "pdf" && !noPicture && (info ? info.preview : true);

    return (
        <div className="w-[280px] max-w-full rounded-xl overflow-hidden bg-white text-[#1c2917]"
            style={{ border: "1px solid rgba(0,0,0,0.08)" }}>
            <a href={url} target="_blank" rel="noopener noreferrer" className="block hover:opacity-95"
                title={`Open ${fileName}`}>
                {showPicture && (
                    <img src={previewUrl!} alt="" loading="lazy" onError={() => setNoPicture(true)}
                        className="block w-full h-36 object-cover object-top border-b"
                        style={{ borderColor: "rgba(0,0,0,0.06)", backgroundColor: "#f5f5f4" }} />
                )}
                <div className="flex items-start gap-2.5 px-3 py-2.5" style={{ backgroundColor: "#f7f8f6" }}>
                    <span aria-hidden className="mt-0.5 flex-shrink-0 rounded-md px-1.5 py-1 text-[10px] font-bold text-white leading-none"
                        style={{ backgroundColor: badge.bg }}>
                        {badge.label}
                    </span>
                    <span className="min-w-0 flex-1">
                        <span className="block text-[10px] font-medium leading-snug break-words line-clamp-2">{fileName}</span>
                        {details && <span className="block mt-0.5 text-[10px] text-[#78716c]">{details}</span>}
                    </span>
                </div>
            </a>
            <a href={url} download={fileName} target="_blank" rel="noopener noreferrer"
                className="flex items-center justify-center gap-1.5 h-9 text-[10px] font-semibold border-t hover:bg-[#f0f9e8]"
                style={{ borderColor: "rgba(0,0,0,0.06)", color: "#427425" }}>
                <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden>
                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
                        d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" />
                </svg>
                Download
            </a>
        </div>
    );
}

// ── Messaging-window strip ───────────────────────────────────────────────────
// Meta and WhatsApp both shut free-form replies 24h after the customer's last
// message. Nothing used to say so, so a carefully typed reply was refused only
// at the moment of sending. This states the position up front — and, on a Meta
// DM, that a human still has seven days.
function WindowStrip({ win }: {
    win: { mode: string; expires_at?: string | null;
           human_agent_until?: string | null; reason?: string };
}) {
    // `now` lives in state, ticking each minute: reading the clock during render
    // is impure, and a countdown that never counts down is worse than no
    // countdown — an agent watching the last hour needs it to move.
    const [now, setNow] = React.useState(() => Date.now());
    React.useEffect(() => {
        const t = setInterval(() => setNow(Date.now()), 60_000);
        return () => clearInterval(t);
    }, []);

    const left = (iso?: string | null) => {
        if (!iso) return "";
        const ms = new Date(iso).getTime() - now;
        if (ms <= 0) return "";
        const h = Math.floor(ms / 3600000);
        const m = Math.floor((ms % 3600000) / 60000);
        return h >= 24 ? `${Math.floor(h / 24)}d ${h % 24}h` : h > 0 ? `${h}h ${m}m` : `${m}m`;
    };

    const look = {
        open:        { bg: "#f0f9e8", bd: "#d6e9c2", fg: "#427425", icon: "🟢" },
        human_agent: { bg: "#fff7ed", bd: "#fed7aa", fg: "#b45309", icon: "🟠" },
        closed:      { bg: "#fef2f2", bd: "#fecaca", fg: "#b91c1c", icon: "🔴" },
    }[win.mode] ?? { bg: "#f5f6f3", bd: "#e8ebe3", fg: "#6b7e64", icon: "•" };

    const text =
        win.mode === "open"
            ? `Reply window open — ${left(win.expires_at)} left`
            : win.mode === "human_agent"
              ? `24h window closed — you can still reply as a human agent for ${left(win.human_agent_until)}. Neema cannot.`
              : win.reason ||
                "Messaging window closed — only an approved template can reach them now.";

    return (
        <div className="mb-2 px-3 py-1.5 rounded-lg flex items-center gap-2 text-[10px] font-medium"
             style={{ backgroundColor: look.bg, border: `1px solid ${look.bd}`, color: look.fg }}>
            <span aria-hidden>{look.icon}</span>
            <span className="leading-snug">{text}</span>
        </div>
    );
}

function VideoBubble({
    src, caption, isInbound, messageId,
}: {
    src: string;
    caption: string | null;
    isInbound: boolean;
    messageId?: string;
}) {
    const [broken, setBroken] = React.useState(false);
    const [url, setUrl] = React.useState(src);
    React.useEffect(() => { setUrl(src); setBroken(false); }, [src]);

    return (
        <div className="space-y-1">
            {broken ? (
                <MediaFallback
                    kind="video"
                    messageId={messageId}
                    isInbound={isInbound}
                    onRecovered={(u) => { setUrl(u); setBroken(false); }}
                />
            ) : (
                <video
                    src={url}
                    controls
                    onError={() => setBroken(true)}
                    className="max-w-full rounded-xl border border-black/10"
                    style={{ maxHeight: 200 }}
                />
            )}
            {caption && (
                <p className="text-xs px-1 leading-relaxed whitespace-pre-wrap">
                    {formatWa(caption)}
                </p>
            )}
        </div>
    );
}

function ImageBubble({
    src,
    analysis,
    caption,
    isInbound,
    messageId,
}: {
    src: string;
    analysis: string | null;
    caption: string | null;
    isInbound: boolean;
    messageId?: string;
}) {
    const [open, setOpen] = React.useState(false);
    const [zoom, setZoom] = React.useState(false);
    const [broken, setBroken] = React.useState(false);
    const [url, setUrl] = React.useState(src);
    const hasAnalysis = !!analysis;

    // A new src (poll refresh, or a background re-host completing) gets a fresh
    // chance to load — never stay stuck on a stale failure.
    React.useEffect(() => { setUrl(src); setBroken(false); }, [src]);

    return (
        <div className="flex flex-col gap-1.5">
            {/* Click to view large IN-APP (lightbox) — no leaving the inbox */}
            {broken ? (
                <MediaFallback
                    kind="image"
                    messageId={messageId}
                    isInbound={isInbound}
                    onRecovered={(u) => { setUrl(u); setBroken(false); }}
                />
            ) : (
                <button type="button" onClick={() => setZoom(true)} className="block">
                    <img
                        src={url}
                        alt={caption || "image"}
                        onError={() => setBroken(true)}
                        className="max-w-full rounded-xl border border-black/10 object-cover cursor-zoom-in"
                        style={{ maxHeight: 240 }}
                    />
                </button>
            )}
            {zoom && !broken && <Lightbox src={url} kind="image" onClose={() => setZoom(false)} />}

            {/* Analysis toggle — same pill style as audio transcript toggle */}
            {hasAnalysis && (
                <button
                    onClick={() => setOpen((o) => !o)}
                    className={[
                        "flex items-center gap-1.5 text-[10px] font-medium",
                        "transition-colors w-fit rounded-full px-2 py-0.5",
                        isInbound
                            ? "text-[#699a32] hover:text-[#427425] bg-[#f0f9e8]"
                            : "text-white/70 hover:text-white bg-white/15",
                    ].join(" ")}
                >
                    {/* magnifier icon */}
                    <svg className="w-3 h-3 flex-shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
                            d="M21 21l-4.35-4.35M17 11A6 6 0 1 1 5 11a6 6 0 0 1 12 0z" />
                    </svg>
                    {open ? "Hide image analysis" : "Show image analysis"}
                    <span style={{ display: "inline-block", transform: open ? "rotate(180deg)" : "rotate(0deg)", transition: "transform 0.15s" }}>▾</span>
                </button>
            )}

            {/* GPT-4o analysis text (collapsible) */}
            {open && analysis && (
                <p className={[
                    "text-[10px] leading-relaxed px-1 whitespace-pre-wrap",
                    isInbound ? "italic text-[#3a5c28]/70" : "text-white/80",
                ].join(" ")}>
                    {analysis}
                </p>
            )}

            {/* Customer's own caption text, rendered below the image */}
            {caption && !caption.startsWith("[") && (
                <p className={[
                    "text-xs px-1 leading-relaxed",
                    isInbound ? "text-[#1a2e0f]" : "text-white/90",
                ].join(" ")}>
                    {caption}
                </p>
            )}
        </div>
    );
}

type MobilePanel = "list" | "thread";

// Thread pagination (owner's rule, 2026-08-19): open with the newest PAGE
// messages, fetch the next PAGE only when the reader scrolls past them — the
// app stays light instead of painting a long customer's history in one go.
const THREAD_PAGE = 50;
// A stable "no messages yet" — a fresh [] per render re-ran every memo and
// effect keyed on the thread.
const NO_MESSAGES: Message[] = [];

// ── Keyboard lift (mobile) ────────────────────────────────────────────────────
// iOS Safari never resizes the layout for the on-screen keyboard — it just
// overlays it — so a composer at the bottom of our fixed-height (100dvh) pane
// disappears under it and the agent types blind. The visualViewport API knows
// the truth: the gap between the layout viewport and the visual one IS the
// keyboard. We translate the composer up by that gap. Android Chrome resizes
// the layout itself (viewport `interactiveWidget: "resizes-content"`), so the
// gap there stays ~0 and this hook is a no-op — no double lift.
function useKeyboardLift(enabled: boolean): number {
    const [lift, setLift] = useState(0);
    useEffect(() => {
        if (!enabled || typeof window === "undefined") { setLift(0); return; }
        const vv = window.visualViewport;
        if (!vv) return;
        const update = () => {
            const gap = Math.max(0, window.innerHeight - vv.height - vv.offsetTop);
            // Ignore URL-bar show/hide jitter — a keyboard is never that short.
            setLift(gap > 60 ? Math.round(gap) : 0);
        };
        update();
        vv.addEventListener("resize", update);
        vv.addEventListener("scroll", update);
        return () => {
            vv.removeEventListener("resize", update);
            vv.removeEventListener("scroll", update);
        };
    }, [enabled]);
    return lift;
}

interface ConversationsViewProps extends SharedViewProps {
    desktopSearchTarget?: HTMLElement | null;
    conversations: Conversation[];
    setConversations: React.Dispatch<React.SetStateAction<Conversation[]>>;
    messages: MessagesMap;
    setMessages: React.Dispatch<React.SetStateAction<MessagesMap>>;
    agents: Agent[];
    orders?: Order[];
    refetchConversations?: () => void;
    // A customer another view (Calls, the call card, Deals, a hub link) asked
    // us to open in-app — by thread id when known, else wa_id/external_id.
    openConvKey?: OpenChatRequest | null;
    onConsumeOpenConvKey?: () => void;
    // True once the conversations list is fresh from the server (not a cached
    // snapshot) — gates the "no conversation yet" verdict on deep links.
    freshLoaded?: boolean;
    // The paged inbox. `conversations` above is its lookup cache (every row
    // ever loaded); inbox.visibleIds says which of them the current filters'
    // server pages returned — that, not the cache, is what the list shows.
    inbox?: Inbox;
    canSeePayments?: boolean;
    canConfirmContacts?: boolean;
    canManageOrders?: boolean;
    /** Tells the page a chat is open on a phone, so it can drop its own
     *  "Neema · Inbox" bar and give the conversation that row. */
    onMobileThreadOpen?: (open: boolean) => void;
    mobileSearchOpen?: boolean;
    closeMobileSearch?: () => void;
}

const CHANNEL_TABS: { id: "all" | Channel; label: string; short: string }[] = [
    { id: "all", label: "All", short: "All" },
    { id: "whatsapp", label: "WhatsApp Business", short: "WA" },
    { id: "facebook", label: "Facebook", short: "FB" },
    { id: "messenger", label: "Messenger", short: "MSG" },
    { id: "instagram", label: "Instagram", short: "IG" },
    // Email + SMS hidden for now — no traffic on those channels yet.
];

// Active-row accent (Figma gold).
const ROW_ACCENT = "#f59e0b";

// Desktop width of the conversation list column: an inch wider than the old
// 340px (1 CSS inch = 96px), so a row's chips sit on one line. Clamped rather
// than fixed — a narrow laptop keeps the old 340 instead of starving the
// thread panel, and only roomy screens pay out the full extra inch.
const LIST_WIDTH = "clamp(340px, 38vw, 436px)";
// Short channel labels for the conversation-row pill (Figma: WA / FB / IG).
const CH_SHORT: Record<Channel, string> = {
    whatsapp: "WA",
    messenger: "MSG",
    facebook: "FB",
    instagram: "IG",
    tiktok: "TT",
    email: "Email",
    sms: "SMS",
};

// Chip order for a unified (multi-channel) customer row — WhatsApp first (it can
// transact), then the social channels.
const CHAN_ORDER: Channel[] = ["whatsapp", "messenger", "facebook", "instagram", "tiktok", "email", "sms"];
export function ConversationsView({
    conversations,
    setConversations,
    messages,
    setMessages,
    agents,
    orders = [],
    onToast,
    isMobile: phone,
    refetchConversations,
    openConvKey,
    onConsumeOpenConvKey,
    freshLoaded,
    inbox,
    canSeePayments = false,
    canConfirmContacts = false,
    canManageOrders = false,
    onMobileThreadOpen,
    mobileSearchOpen = false,
    closeMobileSearch,
    desktopSearchTarget,
}: ConversationsViewProps): React.ReactElement {
    // Preserve a readable thread alongside the workspace rail and chat list.
    // Only the inbox switches to a single pane on small tablets.
    const singlePane = useMaxWidth(959);
    const isMobile = phone || singlePane;
    const drawer = useMaxWidth(1199);
    const [activeConvId, setActiveConvId] = useState<string>("");
    const [callHistory, setCallHistory] = useState<{ conversationId: string; call: ApiCall | null } | null>(null);
    const callHistoryOpener = useRef<HTMLElement | null>(null);
    const queryClient = useQueryClient();
    const callHistoryOpen = callHistory?.conversationId === activeConvId;
    const openCallHistory = (call: ApiCall | null) => {
        if (!activeConvId) return;
        callHistoryOpener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
        setCallHistory({ conversationId: activeConvId, call });
    };
    const closeCallHistory = () => {
        setCallHistory(null);
        requestAnimationFrame(() => callHistoryOpener.current?.focus({ preventScroll: true }));
    };
    const [mobilePanel, setMobilePanel] = useState<MobilePanel>("list");
    useEffect(() => {
        onMobileThreadOpen?.(isMobile && mobilePanel !== "list");
        return () => onMobileThreadOpen?.(false);
    }, [isMobile, mobilePanel, onMobileThreadOpen]);
    const [channelTab, setChannelTab] = useState<"all" | Channel>("all");
    const [tagFilter, setTagFilter] = useState<string>("all");
    const [interceptFilter, setInterceptFilter] = useState<
        "all" | "human" | "ai" | "paused"
    >("all");
    // Bulk selection in the conversation list (see "Bulk selection" below).
    const [selectMode, setSelectMode] = useState(false);
    const [selected, setSelected] = useState<Set<string>>(() => new Set());
    const [bulkBusy, setBulkBusy] = useState(false);
    const anchorRow = useRef<number | null>(null);   // shift-click range anchor
    const longPressed = useRef(false);               // suppress the click it fired from
    // Held in a ref, not a per-row local: the list re-renders on every poll, and
    // a timer captured in a closure that a re-render replaced can never be
    // cleared — the hold would fire after the finger already lifted.
    const pressTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

    const [owner, setOwner] = useState<Owner>("all");
    const [queue, setQueue] = useState<Queue>("all");
    const [paymentSearch, setPaymentSearch] = useState("");
    const [paymentSelection, setPaymentSelection] = useState<{id: string; key: string}>();
    const phoneSearch = phone && mobileSearchOpen;
    const [searchAllChannels, setSearchAllChannels] = useState(false);
    const [moreInboxOpen, setMoreInboxOpen] = useState(false);
    useEffect(() => { if (phoneSearch || !phone) setMoreInboxOpen(false); }, [phoneSearch, phone]);
    const paymentView = !phoneSearch && canSeePayments && (queue === "pending" || queue === "paid");
    const opening = useRef(0);
    const [inspecting, setInspecting] = useState(false);
    const desktopPayments = paymentView && !isMobile && !drawer;
    const fullDesk = paymentView && !desktopPayments && !isMobile && !inspecting;
    const work = !phoneSearch && queue === "attention" ? queue : "all";
    const readFilter = !phoneSearch && canSeePayments && queue === "returning" ? "returning" : "all";
    const filterOwner = phoneSearch ? "all" : owner;
    useEffect(() => {
        if (!canSeePayments && ["returning", "paid", "pending"].includes(queue)) setQueue("all");
    }, [canSeePayments, queue]);
    const [searchQ, setSearchQ] = useState<string>("");
    const [replyDrafts, setReplyDrafts] = useState<Record<string, string>>({});
    const replyText = replyDrafts[activeConvId] ?? "";
    const updateReplyText = useCallback((id: string, value: React.SetStateAction<string>) => {
        if (!id) return;
        setReplyDrafts(previous => {
            const current = previous[id] ?? "";
            const next = typeof value === "function" ? value(current) : value;
            if (next === current) return previous;
            const drafts = {...previous};
            if (next) drafts[id] = next;
            else delete drafts[id];
            return drafts;
        });
    }, []);
    const setReplyText = (value: React.SetStateAction<string>) => updateReplyText(activeConvId, value);
    // Reply-box translate toggle (per conversation): the human types English,
    // the customer receives their own language. undefined = smart default
    // (ON whenever the thread has a detected foreign language).
    const [txMode, setTxMode] = useState<Record<string, boolean>>({});
    const [txPreview, setTxPreview] = useState<{ src: string; text: string; lang: string | null } | null>(null);
    const [txBusy, setTxBusy] = useState(false);
    // The message the agent is replying to. Same-channel → a native threaded reply
    // (reply_to id, shown as a quoted strip on the bubble; WhatsApp delivers it as a
    // native reply too). An explicitly linked channel for the same person
    // can carry the quote as text. An unrelated conversation never receives it.
    const [quoteDraft, setQuoteDraft] = useState<{ msgId?: string; sender?: string; text: string;
        channel: string; mediaUrl?: string; mediaType?: string; conversationId: string; personId?: string | null } | null>(null);
    const [draftVisible, setDraftVisible] = useState<boolean>(false);
    const [draftExpanded, setDraftExpanded] = useState<boolean>(false);
    const [draftText, setDraftText] = useState<string>("");
    const [draftEditing, setDraftEditing] = useState<boolean>(false);
    const [generatingDraft, setGeneratingDraft] = useState<boolean>(false);
    const [transferModal, setTransferModal] = useState<string>();
    const [inboxReview, setInboxReview] = useState<{id: string; kind: "history" | "handoff" | "delivery" | "activity"}>();
    const [handoffFailed, setHandoffFailed] = useState(false);
    const [deliveryDraft, setDeliveryDraft] = useState<{id: string; text: string}>();
    const [fullChatId, setFullChatId] = useState<string>();
    const [noteModal, setNoteModal] = useState<boolean>(false);
    // The header's Note button opens the thread note's editor (owner, 2026-11-15).
    const [noteEditSignal, setNoteEditSignal] = useState(0);
    const [noteText, setNoteText] = useState<string>("");
    const [showFilters, setShowFilters] = useState<boolean>(false);
    // The open chat's "more" menu (hand to a colleague, profile, clear history).
    const [headMenu, setHeadMenu] = useState<boolean>(false);
    const [threadLoading, setThreadLoading] = useState(false);
    // A failed thread load must say so — "No messages yet" over a fetch that
    // errored reads as an empty conversation, and a spinner with no timeout
    // read as "loading forever" (owner, 2026-08-19).
    const [threadError, setThreadError] = useState(false);
    const [sending, setSending] = useState(false);
    // Meta/WhatsApp messaging window for the open thread — fetched per thread so
    // the composer can say what will happen BEFORE a reply is typed.
    const [window24, setWindow24] = useState<{
        mode: "open" | "human_agent" | "closed" | "n/a";
        expires_at?: string | null;
        human_agent_until?: string | null;
        reason?: string;
    } | null>(null);
    const [workspaceTab, setWorkspaceTab] = useState<"profile" | "insights" | "activity" | "lead-score">("profile");
    const activityLogOpen = workspaceTab === "activity";
    const profileDrawer = isMobile || drawer;
    const [activitySource, setActivitySource] = useState<{id: string; at: string | null; messageId?: string | null}>();
    const closeActivity = () => setWorkspaceTab("profile");
    const [neemaTool, setNeemaTool] = useState<{id: string; mode: "ask" | "answer"}>();
    const [activity, setActivity] = useState<{scope:string; events:ApiActivityEvent[]; orders?:boolean; failed?:boolean; hold?: WorkspaceHold | null; quote?: WorkspaceQuote | null}>();
    const [activityRetry, retryActivity] = useState(0);
    const [clearConfirm, setClearConfirm] = useState(false);
    const [clearing, setClearing] = useState(false);
    const [panelFacts, setPanelFacts] = useState<{id: string; facts: CustomerGlance}>();
    const onPanelFacts = useCallback((id: string, facts: CustomerGlance) => setPanelFacts({id, facts}), []);
    const [mobileCrmOpen, setMobileCrmOpen] = useState(false);
    useEffect(() => {
        if (!profileDrawer) setMobileCrmOpen(false);
    }, [profileDrawer]);
    // The reply box, so "Use as reply" (a call's follow-up) and the customer
    // panel ("Ask for their WhatsApp number") can put text in it — never send it.
    const composerRef = useRef<HTMLTextAreaElement>(null);
    // The reply box only shows once this agent holds the chat — until then a
    // suggestion waits in the draft (it appears the moment they pick it up).
    const canComposeRef = useRef(false);
    const putInComposer = useCallback((text: string, conversationId = activeConvId) => {
        if (conversationId === activeConvId && !canComposeRef.current) {
            onToast("The reply is ready — pick up the chat to edit and send it", "warning");
        }
        // Never throw away what the agent already typed: the suggestion goes
        // under it (and a second tap on the same suggestion is a no-op).
        updateReplyText(conversationId, cur => {
            const had = cur.trim();
            if (!had) return text;
            if (cur.includes(text)) return cur;
            return `${cur.trimEnd()}\n\n${text}`;
        });
        setMobileCrmOpen(false);
        requestAnimationFrame(() => {
            const t = composerRef.current;
            if (t?.dataset.conversationId !== conversationId) return;
            t.focus({ preventScroll: true });
            t.style.height = "auto";
            t.style.height = Math.min(t.scrollHeight, 132) + "px";
            t.setSelectionRange(t.value.length, t.value.length);
            t.scrollTop = t.scrollHeight;
            // The taller reply box shrinks the thread: keep a reader who was
            // at the newest message there.
            if (nearBottomRef.current) messagesEndRef.current?.scrollIntoView({ block: "end" });
        });
    }, [activeConvId, onToast, updateReplyText]);
    // "Open chat" for a caller who has never messaged: there is no thread to
    // open, so the pane says so plainly and offers what the agent can do.
    const [noChat, setNoChat] = useState<{ waId: string; name: string | null; prefill: string | null } | null>(null);
    // Calls land in the thread as pills: refresh the first page (merged, so
    // older pages survive) when this customer's call changes — debounced, as
    // one call sends several events.
    const callRefreshTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
    // Tracks unread count at the moment a thread is opened — used to place the "N new" divider
    const [unreadSnapshot, setUnreadSnapshot] = useState<
        Record<string, number>
    >({});

    const { data: session } = useSession();
    const currentAgentId = (session as any)?.user?.id as string | undefined;

    // ── Fetch current agent profile to get role/permissions ──────────────────
    const [currentAgent, setCurrentAgent] = useState<{
        role: string;
        is_superuser: boolean;
    } | null>(null);

    useEffect(() => {
        if (!currentAgentId) return;

        // Retry up to 3 times with backoff — token may not be on window yet
        // on the very first render if page.tsx hasn't flushed it
        let attempts = 0;
        const fetchMe = () => {
            attempts++;
            profileApi
                .me()
                .then((data) => {
                    setCurrentAgent({
                        role: data.role,
                        is_superuser: data.is_superuser,
                    });
                })
                .catch((e) => {
                    // Retry on 401 up to 3 times with increasing delay
                    if (attempts < 3 && String(e).includes("401")) {
                        setTimeout(fetchMe, attempts * 400);
                    } else {
                        console.error("profileApi.me() error:", e);
                    }
                });
        };

        fetchMe();
    }, [currentAgentId]);

    const currentRole = currentAgent?.role;
    const isSuperuser = currentAgent?.is_superuser ?? false;
    const isAdminOrSuper = isSuperuser || currentRole === "admin";
    const canHandleConversations = isAdminOrSuper || currentRole === "agent";

    // ── Media attachment state (multi-select) ─────────────────────────────────
    // Each picked file carries its own object-URL preview AND its own caption —
    // like WhatsApp: attach several, write a caption under each (or leave blank),
    // then send them all in one go.
    type MediaItem = { id: string; file: File; previewUrl: string | null; caption: string };
    const [mediaItems, setMediaItems] = useState<MediaItem[]>([]);
    const [uploadingMedia, setUploadingMedia] = useState(false);
    const fileInputRef = useRef<HTMLInputElement>(null);

    // ── Composer (owner, 2026-11-09) ──────────────────────────────────────────
    // Secondary tools open on demand: emoji, the attachment kinds, Neema's
    // tools. One send path each — sendReply (text), sendMedia (files),
    // sendVoice (a recording) — and every one refuses a second press while
    // the first is still going (sendingRef), so nothing goes out twice.
    const [emojiOpen, setEmojiOpen] = useState(false);
    const [attachOpen, setAttachOpen] = useState(false);
    const [toolsOpen, setToolsOpen] = useState(false);
    const [attachAccept, setAttachAccept] = useState<string | null>(null);
    const [enterSends, setEnterSends] = useEnterSends();
    const [sendingVoice, setSendingVoice] = useState(false);
    const sendingRef = useRef(false);
    const voice = useVoiceRecorder(useCallback((m: string) => onToast(m, "error"), [onToast]));
    const messagesEndRef = useRef<HTMLDivElement>(null);
    // How far the on-screen keyboard covers the pane right now (mobile only).
    const showProfile = () => { if (profileDrawer) setMobileCrmOpen(true); };
    const kbLift = useKeyboardLift(isMobile);
    useEffect(() => {
        // When the keyboard rises, keep the conversation's tail in view above
        // the lifted composer instead of leaving it buried.
        if (kbLift) messagesEndRef.current?.scrollIntoView({ block: "end" });
    }, [kbLift]);
    const prevMessageCount = useRef<number>(0);

    // ── Load messages for a conversation (always fetches fresh) ───────────────
    const [threadHasMore, setThreadHasMore] = useState<Record<string, boolean>>({});
    const threadHasMoreRef = useRef(threadHasMore);
    threadHasMoreRef.current = threadHasMore;
    const [loadingOlder, setLoadingOlder] = useState(false);
    const threadScrollRef = useRef<HTMLDivElement>(null);
    // While an older page is being prepended, the new-message autoscroll must
    // hold still — yanking the reader to the bottom mid-scroll is the exact
    // heaviness this pagination removes.
    const holdAutoScroll = useRef(false);
    // Whether the reader is at (or within a line of) the newest message.
    const nearBottomRef = useRef(true);

    // The thread's first page is ONE cancellable read: opening another chat
    // cancels it, and only the newest open may touch the pane's loading and
    // error state. A late answer for a chat no longer open used to clear the
    // open chat's spinner, or put its own error over it (2026-12-12).
    const firstPage = useRef<LatestRead | null>(null);
    firstPage.current ??= new LatestRead();
    const messagesRef = useRef(messages);
    messagesRef.current = messages;
    const openConvRef = useRef(activeConvId);
    openConvRef.current = activeConvId;
    useEffect(() => () => firstPage.current?.cancel(), []);
    // A cleared history ends every read that began before it: the open's, a
    // quiet refresh, an older page, the read after a send. Each compares the
    // thread's epoch from before its request with the one it finds on return;
    // a snapshot taken before the clear can no longer refill the thread.
    // Rows an older-page read put in each thread. A first-page read that is
    // deciding what arrived while it was away must not count these: they are
    // history, and an older page landing mid-read is not a live message.
    const olderRows = useRef(new Map<string, Set<string>>());
    const threadEpochs = useRef<ThreadEpochs | null>(null);
    threadEpochs.current ??= new ThreadEpochs();
    const epochOf = useCallback((id: string) => threadEpochs.current!.of(id), []);
    const historyCleared = useCallback((id: string) => {
        threadEpochs.current!.bump(id);
        olderRows.current.delete(id);
        messagesRef.current = { ...messagesRef.current, [id]: [] };
        if (openConvRef.current === id) {
            firstPage.current!.cancel();
            setThreadLoading(false);
            setThreadError(false);
            setLoadingOlder(false);
            holdAutoScroll.current = false;
        }
        setThreadHasMore((sMap) => ({ ...sMap, [id]: false }));
        setMessages((m) => ({ ...m, [id]: [] }));
    }, [setMessages]);

    const loadMessages = useCallback(
        async (convId: string, silent = false) => {
            if (!convId) return;
            // A quiet refresh (poll, after-send, live event) is not the open:
            // it neither cancels the open's read nor shows anything itself.
            const read = silent ? null : firstPage.current!.start();
            const epoch = epochOf(convId);
            const mine = () => epoch === epochOf(convId) && (!read || firstPage.current!.isLatest(read.seq));
            // What is held as the read begins: anything added after this
            // (a live message, a send) is newer than the server's answer.
            const startIds = (messagesRef.current[convId] ?? []).map((x) => String(x.id));
            if (read) {
                // Messages already held for this chat show at once; the read
                // below refreshes them. Only a chat never loaded waits.
                setThreadLoading(!(messagesRef.current[convId] ?? []).length);
                setThreadError(false);
            }
            try {
                const msgs = await conversationsApi.messages(convId, { limit: THREAD_PAGE }, read?.signal);
                if (!mine()) return;
                // Any read that lands for the open chat ends its error notice.
                if (convId === openConvRef.current) setThreadError(false);
                // A quiet refresh merges so already-loaded older pages survive.
                // An open keeps a send in flight and whatever arrived since the
                // read began; older pages only where they join the new page.
                const fold = (held: Message[]) => reopenThread(held, msgs, THREAD_PAGE, {
                    startIds, hadMore: threadHasMoreRef.current[convId],
                    olderIds: olderRows.current.get(convId),
                });
                const now = messagesRef.current[convId] ?? [];
                const folded = silent ? null : fold(now);
                // Held at once, ahead of the render: an older page landing
                // next must judge its boundary against this, not the last paint.
                if (folded) {
                    messagesRef.current = { ...messagesRef.current, [convId]: folded.rows };
                    threadHasMoreRef.current = { ...threadHasMoreRef.current, [convId]: folded.hasMore };
                }
                setMessages((m) => ({
                    ...m,
                    [convId]: silent ? mergeThread(m[convId] ?? [], msgs)
                        : (m[convId] ?? []) === now ? folded!.rows : fold(m[convId] ?? []).rows,
                }));
                if (folded) setThreadHasMore((sMap) => ({ ...sMap, [convId]: folded.hasMore }));
            } catch {
                // Cancelled (another chat was opened) or superseded: silent.
                if (read && mine() && !read.signal.aborted && convId === openConvRef.current) {
                    setThreadError(true);
                    // With the last good messages still on screen the pane
                    // says so in place and offers a retry; a toast is for the
                    // chat that has nothing to show.
                    if (!(messagesRef.current[convId] ?? []).length)
                        onToast("Failed to load messages", "error");
                }
            } finally {
                if (read && mine()) setThreadLoading(false);
            }
        },
        [setMessages, onToast, epochOf],
    );

    // The connection came back while the open chat still says it could not
    // load: read it again without being asked.
    const reconnecting = inbox?.reconnecting, wentOffline = inbox?.offline;
    useEffect(() => {
        if (threadError && !reconnecting && !wentOffline && openConvRef.current)
            loadMessages(openConvRef.current);
        // Only a change in the connection retries; the error itself must not.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [reconnecting, wentOffline]);

    // Scrolling up past the loaded page fetches the previous THREAD_PAGE and
    // prepends it, keeping the reader's scroll position pinned to the message
    // they were looking at.
    const loadOlder = useCallback(async () => {
        const convId = activeConvId;
        if (!convId || loadingOlder || !threadHasMore[convId]) return;
        const list = messages[convId] ?? [];
        const oldest = pagingBoundary(list);
        if (!oldest?.created_at) return;
        setLoadingOlder(true);
        holdAutoScroll.current = true;
        const el = threadScrollRef.current;
        const prevH = el?.scrollHeight ?? 0;
        const prevTop = el?.scrollTop ?? 0;
        const epoch = epochOf(convId);
        try {
            const older = await conversationsApi.messages(convId, {
                before: oldest.created_at, limit: THREAD_PAGE,
            });
            // The history was cleared while this page was on its way.
            if (epoch !== epochOf(convId)) { holdAutoScroll.current = false; return; }
            // The page was asked beneath `oldest`. If a first-page read has
            // since replaced what is held, that is no longer the boundary:
            // the page is dropped, and scrolling pages from the new one.
            const boundaryId = String(oldest.id);
            const done = commitOlderPage(messagesRef.current[convId] ?? [], older, boundaryId, THREAD_PAGE);
            if (!done) { holdAutoScroll.current = false; return; }
            const paged = olderRows.current.get(convId) ?? new Set<string>();
            for (const x of older) paged.add(String(x.id));
            olderRows.current.set(convId, paged);
            messagesRef.current = { ...messagesRef.current, [convId]: done.rows };
            threadHasMoreRef.current = { ...threadHasMoreRef.current, [convId]: done.hasMore };
            setThreadHasMore((sMap) => ({ ...sMap, [convId]: done.hasMore }));
            if (older.length) {
                setMessages((m) => ({
                    ...m,
                    [convId]: commitOlderPage(m[convId] ?? [], older, boundaryId, THREAD_PAGE)?.rows ?? m[convId] ?? [],
                }));
                requestAnimationFrame(() => {
                    const el2 = threadScrollRef.current;
                    if (el2) el2.scrollTop = el2.scrollHeight - prevH + prevTop;
                    holdAutoScroll.current = false;
                });
            } else {
                holdAutoScroll.current = false;
            }
        } catch {
            holdAutoScroll.current = false;   // quiet — scrolling again retries
        } finally {
            setLoadingOlder(false);
        }
    }, [activeConvId, loadingOlder, threadHasMore, messages, setMessages, epochOf]);

    // ── Auto-select & load the first conversation on initial data load ────────
    useEffect(() => {
        if (conversations.length > 0 && !activeConvId) {
            const firstId = conversations[0].id;
            setActiveConvId(firstId);
            loadMessages(firstId);
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [conversations.length > 0, activeConvId]);

    const activeConv = conversations.find((c) => c.id === activeConvId);
    const quoted = quoteDraft && (quoteDraft.conversationId === activeConvId ||
        !!quoteDraft.personId && quoteDraft.personId === activeConv?.person_id) ? quoteDraft : null;
    // Resolve from the same loaded channels even when the list is filtered.
    const identities = useMemo(() => {
        const byPerson = new Map<string, Conversation[]>();
        for (const c of conversations) {
            if (!c.person_id) continue;
            const rows = byPerson.get(c.person_id) ?? [];
            rows.push(c);
            byPerson.set(c.person_id, rows);
        }
        return new Map(conversations.map(c => [c.id, withLeadStage(c, byPerson.get(c.person_id ?? "") ?? [])]));
    }, [conversations]);
    const activeMessages: Message[] = messages[activeConvId] ?? NO_MESSAGES;
    const threadCalls = useMemo(() => activeMessages.flatMap(message => message.call ? [message.call] : []), [activeMessages]);
    // Memoized: this sort ran inline in the thread JSX on EVERY render of the
    // view (each keystroke, poll, ws event), allocating Dates per comparison.
    const sortedActiveMessages = useMemo(() => [...activeMessages].sort((a, b) => {
        const tA = new Date(a.created_at ?? 0).getTime() +
            (a.type === "system_event" && (a.event_kind === "escalated" || (a.event_kind === "intercept" && !a.agent_name)) ? 1 : 0);
        const tB = new Date(b.created_at ?? 0).getTime() +
            (b.type === "system_event" && (b.event_kind === "escalated" || (b.event_kind === "intercept" && !b.agent_name)) ? 1 : 0);
        return tA - tB;
    }), [activeMessages]);

    // What the thread paints. The server sends a customer's calls with the
    // first page whatever their age; while older messages are still unloaded,
    // a call older than the oldest loaded message would sit at the top out of
    // place — it appears once scrolling back reaches its day.
    // Internal notes live in the thread note above the reply box, not in the
    // chat (owner, 2026-11-15: "too many and too long").
    const threadNotes = useMemo(() => activeMessages.filter((m) => m.isNote), [activeMessages]);

    useEffect(() => {
        if (!activitySource || activitySource.id !== activeConvId || threadLoading || mobileCrmOpen) return;
        const target = activitySource.at ? Date.parse(activitySource.at) : NaN;
        const frame = requestAnimationFrame(() => {
            const nodes = Array.from(threadScrollRef.current?.querySelectorAll<HTMLElement>("[data-activity-message-at]") || []);
            let closest: HTMLElement | undefined;
            let distance = Infinity;
            for (const node of nodes) {
                if (activitySource.messageId === node.dataset.activityMessageId) {
                    closest = node;
                    distance = 0;
                    break;
                }
                if (activitySource.messageId) continue;
                const gap = Math.abs(Date.parse(node.dataset.activityMessageAt || "") - target);
                if (gap < distance) { closest = node; distance = gap; }
            }
            // Older or deleted sources may be outside the messages currently loaded.
            if (closest && distance <= 10 * 60 * 1000) {
                closest.scrollIntoView({block: "center"});
                if (activitySource.messageId) {
                    const bubble = closest.firstElementChild ?? closest;
                    bubble.animate([{opacity: 0.65}, {opacity: 1}], {duration: 1000});
                }
            } else if (activitySource.messageId) {
                onToast("Chat opened. Scroll up to find the quoted message.");
            }
            setActivitySource(undefined);
        });
        return () => cancelAnimationFrame(frame);
    }, [activitySource, activeConvId, mobileCrmOpen, threadLoading, onToast]);
    const threadItems = useMemo(() => {
        if (!threadHasMore[activeConvId]) return sortedActiveMessages;
        const oldest = sortedActiveMessages.find((m) => m.type !== "system_event" && m.created_at);
        if (!oldest) return sortedActiveMessages;
        const floor = new Date(oldest.created_at).getTime();
        return sortedActiveMessages.filter((m) => !(m.type === "system_event" && m.event_kind === "call"
            && new Date(m.created_at ?? 0).getTime() < floor));
    }, [sortedActiveMessages, threadHasMore, activeConvId]);

    // The same receipt can be returned with the source comment and its public
    // reply, even on different pages. Prefer the public bubble when loaded.
    const privateReplyAnchors = useMemo(() => {
        const anchors = new Map<string, string>();
        for (const message of threadItems) {
            const reply = message.private_reply;
            if (reply && (message.direction === "outbound" || !anchors.has(reply.comment_id))) {
                anchors.set(reply.comment_id, message.id);
            }
        }
        return anchors;
    }, [threadItems]);

    // A WhatsApp voicemail is part of its call: when that call's card is in the
    // thread, the audio plays inside the card instead of as a separate bubble.
    // A call notice Meta sends (a call-related type it won't show businesses)
    // folds into the nearest call card the same way.
    const { voicemailByCall, noticesByCall, foldedIds } = useMemo(() => {
        const callRows = threadItems.filter((m) => m.call?.call_id).map((m) => m.call!);
        const calls = new Set(callRows.map((c) => c.call_id));
        const vm = new Map<string, Message>();
        const notices = new Map<string, Message[]>();
        const folded = new Set<string>();
        for (const m of threadItems) {
            const cid = m.meta?.kind === "voicemail" ? m.meta.call_id : undefined;
            if (cid && calls.has(cid) && !vm.has(cid)) { vm.set(cid, m); folded.add(m.id); continue; }
            if (m.meta?.kind === "call_notice") {
                const near = nearestCallId(m.created_at, callRows);
                if (near) {
                    notices.set(near, [...(notices.get(near) ?? []), m]);
                    folded.add(m.id);
                }
            }
        }
        return { voicemailByCall: vm, noticesByCall: notices, foldedIds: folded };
    }, [threadItems]);

    // WhatsApp-style albums: runs of ≥2 consecutive image messages from the same
    // side collapse into one collage bubble (the first message renders the grid;
    // the rest render nothing). Clicking opens the sequential viewer.
    const albumOf = useMemo(() => {
        const map = new Map<string, { lead: boolean; items: Message[] }>();
        let run: Message[] = [];
        const flush = () => {
            if (run.length >= 2) {
                const items = run;
                items.forEach((m, i) => map.set(m.id, { lead: i === 0, items }));
            }
            run = [];
        };
        for (const m of sortedActiveMessages) {
            const isImg = m.type !== "system_event" && !m.isNote &&
                (m as any).media_type === "image" && (m as any).media_url &&
                m.meta?.kind !== "sticker";        // a sticker is never part of a photo album
            const prevM = run[run.length - 1];
            if (isImg && (!prevM || (prevM.direction === m.direction && prevM.sender === m.sender))) {
                run.push(m);
            } else {
                flush();
                if (isImg) run.push(m);
            }
        }
        flush();
        return map;
    }, [sortedActiveMessages]);
    const [albumViewer, setAlbumViewer] = useState<{ items: AlbumItem[]; start: number } | null>(null);
    const albumItemsOf = (msgs: Message[]): AlbumItem[] => msgs.map((m) => ({
        src: (m as any).media_url as string,
        caption: (m.text || "").trim() && !(m.text || "").trim().startsWith("[")
            ? (m.text || "").trim() : null,
    }));

    // Jump to the same person's conversation on another channel (clicking a
    // linked identity in the customer panel). WhatsApp real numbers open wa.me in
    // the sidebar itself; everything else lands here and we switch the thread.
    // Open a conversation another view requested (Calls → "message in Neema").
    // Match by wa_id/external_id, preferring a WhatsApp thread for a caller.
    useEffect(() => {
        if (!openConvKey) return;
        // A deep link (hub → Neema) can land before the inbox has loaded —
        // don't consume the key against an empty list.
        if (conversations.length === 0 && !openConvKey.conversationId && !freshLoaded) return;
        const req = openConvKey;
        // "digits|REF" — the hub sends the phone plus the order number, because
        // a Meta customer's thread is keyed by PSID and their phone may exist
        // nowhere in identities. The order number is the strongest key.
        const [rawKey, refPart] = req.key.split("|");
        const key = rawKey.replace(/^\+/, "");
        // Land on the thread; a call's suggested follow-up goes in the reply
        // box (never sent). Re-opening the thread already on screen keeps its
        // loaded pages and the scroll where they are.
        const land = (id: string) => {
            setInspecting(true);
            opening.current++;
            closeActivity();
            setNoChat(null);
            if (id === activeConvId) { if (isMobile) setMobilePanel("thread"); }
            else handleSelectConv(id);
            if (req.prefill) putInComposer(req.prefill, id);
        };
        // A thread this list hasn't loaded (the inbox is paged): fetch the one
        // conversation and reveal it, or the pane would say "Select a
        // conversation" even though we know exactly which one it is.
        const reveal = async (id: string) => {
            if (conversations.some((c) => c.id === id)) return;
            try {
                const one = mapConversation(await conversationsApi.get(id));
                if (inbox) inbox.reveal([one]);
                else setConversations?.((prev) => (prev.some((c) => c.id === id) ? prev : [one, ...prev]));
            } catch {
                // Still select it: messages load by id, so the thread opens
                // even if the row could not be added.
            }
        };
        // The caller (a call row, the call card) already knows the thread.
        if (req.conversationId) {
            const id = req.conversationId;
            onConsumeOpenConvKey?.();
            reveal(id).then(() => land(id));
            return;
        }
        const matches = conversations.filter(
            (c) => c.wa_id === key || c.external_id === key || c.wa_id === rawKey,
        );
        const conv = matches.find((c) => c.channel === "whatsapp") ?? matches[0];
        // Full open semantics (messages load, unread clears) — selecting the id
        // alone leaves the thread pane empty until the 20s poll catches up.
        if (conv) land(conv.id);
        // A cached snapshot may simply not contain a brand-new conversation —
        // don't declare "no conversation" until the fresh list has arrived.
        else if (!freshLoaded) return;
        else {
            // Not directly keyed — ask the server to walk order -> person ->
            // identities (the Meta case: order carries a phone, thread a PSID).
            conversationsApi
                .resolve(key, refPart || undefined)
                .then(async ({ conversation_id }) => {
                    if (!conversation_id) {
                        // A caller who never messaged has no chat to open: say
                        // so in the thread pane (with what the agent CAN do),
                        // instead of a toast over whatever thread was open.
                        setInspecting(true);
                        setNoChat({ waId: key, name: req.name ?? null, prefill: req.prefill ?? null });
                        if (isMobile) setMobilePanel("thread");
                        return;
                    }
                    // The list paints from a snapshot capped at 600 rows, so a
                    // link to an older thread must add it to the list first.
                    await reveal(conversation_id);
                    land(conversation_id);
                })
                .catch(() => onToast?.("Could not look up that chat.", "error"));
        }
        onConsumeOpenConvKey?.();
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [openConvKey, conversations, freshLoaded, onConsumeOpenConvKey, onToast, setConversations]);

    const openIdentityConversation = async (channel: string, externalId: string) => {
        const matches = (c: Conversation) =>
            c.channel === channel &&
            (c.external_id === externalId || c.wa_id === externalId);
        const conv = conversations.find(matches);
        if (conv) { handleSelectConv(conv.id); return; }
        // Not among the rows loaded — the inbox is paged, so absence here is
        // not absence. This used to say "No conversation on that channel yet"
        // for any thread that simply was not loaded. Ask for THAT channel and
        // THAT id, and accept only an exact match: the general resolver would
        // prefer a WhatsApp thread when the customer clicked Messenger.
        if (inbox) {
            try {
                const res = await conversationsApi.page({ limit: 5, channel, q: externalId });
                const hit = res.items.map(mapConversation).find(matches);
                if (hit) { inbox.reveal([hit]); handleSelectConv(hit.id); return; }
            } catch { /* fall through to the honest message */ }
        }
        onToast?.("No conversation on that channel yet.", "warning");
    };

    const openPrivateMessenger = async (id: string) => {
        try {
            const thread = conversations.find((c) => c.id === id) ?? mapConversation(await conversationsApi.get(id));
            if (thread.channel !== "messenger") throw new Error("Unexpected conversation channel");
            if (!conversations.some((c) => c.id === id)) {
                if (inbox) inbox.reveal([thread]);
                else setConversations((previous) => previous.some((c) => c.id === id) ? previous : [thread, ...previous]);
            }
            handleSelectConv(id);
        } catch {
            onToast("Could not open the Messenger conversation.", "error");
        }
    };

    // ── Ownership helpers (depend on activeConv) ──────────────────────────────
    // isOwner: current agent is the one who intercepted this conversation
    const isOwner =
        !!activeConv && activeConv.assigned_agent_id === currentAgentId;

    // convOwnedByOther: conv is human-intercepted by a different agent
    const convOwnedByOther =
        !!activeConv &&
        activeConv.intercept_mode === "human" &&
        !!activeConv.assigned_agent_id &&
        activeConv.assigned_agent_id !== currentAgentId;

    // Only the SUPER ADMIN may act on a chat someone else holds (take over,
    // reply, release, pause, transfer). Everyone else — admins included —
    // asks the holder to release it, or asks the super admin (owner,
    // 2026-11-04). An admin keeps every power on chats nobody holds.
    const canOverride = isSuperuser;
    const adminHere = isSuperuser || (isAdminOrSuper && !convOwnedByOther);

    // canActOnThisConv: can perform Pause/Resume/Transfer.
    // True when agent has permissions AND (owns the conv, OR is admin/super,
    // OR the conv isn't currently human-intercepted by someone else).
    const canCompose = !!activeConv && activeConv.intercept_mode === "human" &&
        (activeConv.assigned_agent_id === currentAgentId || adminHere);
    useEffect(() => { canComposeRef.current = canCompose; }, [canCompose]);
    const canActOnThisConv =
        canHandleConversations &&
        (isOwner || adminHere || activeConv?.intercept_mode !== "human");

    // ── Scroll to bottom only when new messages arrive ────────────────────────
    // …and only when the reader is at the bottom already (or just sent one):
    // a call pill or a colleague's message landing while they read older
    // history must not yank them down. A summary card growing under the
    // last item keeps a reader at the bottom pinned to it.
    useEffect(() => {
        const count = activeMessages.length;
        const grew = count > prevMessageCount.current;
        prevMessageCount.current = count;
        if (holdAutoScroll.current) return;
        const last = activeMessages[activeMessages.length - 1];
        const mine = !!last && String(last.id).startsWith("optimistic-");
        if (grew && (nearBottomRef.current || mine)) {
            messagesEndRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
        } else if (!grew && nearBottomRef.current) {
            const el = threadScrollRef.current;
            if (el && el.scrollHeight - el.scrollTop - el.clientHeight > 2) el.scrollTop = el.scrollHeight;
        }
    }, [activeMessages]);

    useEffect(() => {
        prevMessageCount.current = 0;
        nearBottomRef.current = true;
        setTimeout(() => {
            messagesEndRef.current?.scrollIntoView({ behavior: "instant" });
        }, 50);
    }, [activeConvId]);

    // The sales summary and payment strip can arrive after the first scroll.
    // Keep the latest message visible without moving a reader in older history.
    useEffect(() => {
        const el = threadScrollRef.current;
        if (!el || fullDesk || noChat || !activeConvId) return;
        const observer = new ResizeObserver(() => {
            if (nearBottomRef.current && !holdAutoScroll.current && el.clientHeight > 0) {
                el.scrollTop = el.scrollHeight;
            }
        });
        observer.observe(el);
        return () => observer.disconnect();
    }, [activeConvId, mobilePanel, fullDesk, noChat, isMobile, !!activeConv]);

    // ── Poll active thread as a WebSocket fallback (WS is primary; skip
    // ticks while the tab is hidden) ──────────────────────────────────────────
    useEffect(() => {
        if (!activeConvId) return;
        const timer = setInterval(() => {
            if (document.visibilityState === "hidden") return;
            loadMessages(activeConvId, true);
        }, 20000);
        return () => clearInterval(timer);
    }, [activeConvId, loadMessages]);

    // Scope the ledger to the selected identity. A slow request from the
    // previous chat must never flash in the next customer's Journey.
    const activityScope = JSON.stringify([activeConvId, activeConv?.person_id, currentAgentId, canSeePayments]);
    const ledger = activity?.scope === activityScope ? activity : undefined;
    const workspaceHold = ledger?.hold && Date.parse(ledger.hold.until) > Date.now() ? ledger.hold : null;
    const workspaceQuote = canSeePayments && ledger?.orders ? ledger.quote : null;
    useEffect(() => {
        if (!activeConvId || noChat) return;
        setActivity(undefined);
        let stale = false;
        let busy = false;
        async function load() {
            if (busy || document.hidden) return;
            busy = true;
            try {
                const data = await conversationsApi.activity(activeConvId, "customer", true);
                if (!Array.isArray(data?.events)) throw new Error("Missing activity events");
                if (!stale) setActivity({scope:activityScope, events:data.events, orders:canSeePayments && data.orders_visible === true, hold:data.hold, quote:data.quote});
            } catch {
                if (!stale) setActivity({scope:activityScope, events:[], failed:true});
            } finally { busy = false; }
        }
        void load();
        const timer = setInterval(load, 60000);
        document.addEventListener("visibilitychange", load);
        return () => {
            stale = true;
            clearInterval(timer);
            document.removeEventListener("visibilitychange", load);
        };
    }, [activeConvId, activityScope, noChat, activityRetry]);

    // ── Messaging window for the open thread ──────────────────────────────────
    // Refreshed on open and on every new message (an inbound reopens it).
    useEffect(() => {
        if (!activeConvId) { setWindow24(null); return; }
        let cancelled = false;
        conversationsApi.window(activeConvId)
            .then((w) => { if (!cancelled) setWindow24(w); })
            .catch(() => { if (!cancelled) setWindow24(null); });
        return () => { cancelled = true; };
    }, [activeConvId, activeMessages.length]);

    // ── Reset draft when switching conversations ──────────────────────────────
    useEffect(() => {
        setDraftVisible(false);
        setDraftExpanded(false);
        setDraftText("");
        setDraftEditing(false);
        if (!activeConvId) return;
        const conv = conversations.find((c) => c.id === activeConvId);
        if (conv?.intercept_mode === "human") {
            conversationsApi
                .latestDraft(activeConvId)
                .then((res) => {
                    if (res.draft) {
                        setDraftText(res.draft);
                        setDraftVisible(true);
                        // Don't auto-expand — show pill only
                    }
                })
                .catch(() => {});
        }
    }, [activeConvId]);

    // ── WebSocket: live events for the active conversation ────────────────────
    useConversationEvents(activeConvId, (event) => {
        if (event.type === "message_edited" && event.conversationId === activeConvId && activeConvId &&
            event.id && typeof event.text === "string") {
            setMessages((current) => ({
                ...current,
                [activeConvId]: (current[activeConvId] ?? []).map((message) =>
                    String(message.id) === String(event.id)
                        ? { ...message, text: event.text, translation: null, translated_from: null }
                        : message),
            }));
        }
        if (
            event.type === "ai_draft_ready" &&
            event.conversationId === activeConvId
        ) {
            setDraftText(event.draft ?? "");
            setDraftVisible(true);
            setDraftExpanded(false); // notify but don't auto-open
            setDraftEditing(false);
        }
        if (
            event.type === "new_message" &&
            event.conversationId === activeConvId
        ) {
            // The customer wrote into the chat that is open on screen: it is
            // being read as it arrives, so it never counts as unread.
            if (inbox && (event.direction === "inbound" || event.sender === "user" || event.sender === "customer")) {
                if (readTimer.current) clearTimeout(readTimer.current);
                const id = activeConvId;
                readTimer.current = setTimeout(() => inbox.markRead(id), 1200);
            }
            const msg: Message = {
                id: event.id ?? crypto.randomUUID(),
                type: "message",
                direction: event.direction ?? "outbound",
                sender: event.sender ?? "ai",
                text: event.text,
                created_at: event.created_at ?? new Date().toISOString(),
                // Media fields from WebSocket broadcast
                media_type: event.mediaType ?? undefined,
                media_id: event.mediaId ?? undefined,
                media_url: event.mediaUrl ?? undefined,
                media_caption: event.mediaCaption ?? undefined,
                mime_type: event.mimeType ?? undefined,
                filename: event.filename ?? undefined,
                // What a non-plain message IS (location, reaction, unsupported …)
                meta: event.meta ?? null,
                // Sent-in-their-language replies carry the human's English
                translation: event.translation ?? undefined,
                translated_from: event.translatedFrom ?? undefined,
                // A voice note arrives "queued" — its words follow (voice_transcript).
                transcript_status: event.transcriptStatus ?? undefined,
                // Who on the team sent it — the bubble's label, as on reload.
                ...(event.agentName ? { agent_name: event.agentName } : {}),
            } as Message;
            setMessages((m) => {
                const existing = m[activeConvId] ?? [];
                // Primary dedup: exact DB id match
                if (existing.some((x) => x.id === msg.id)) return m;
                // A team reply whose event carried no id (an older server, or a
                // save that failed): the same words from the same side within
                // 15s are the message already shown — never a second "Agent"
                // bubble beside the named one.
                if (!event.id && msg.sender === "human_agent" && msg.text) {
                    const tMs = new Date(msg.created_at).getTime();
                    if (existing.some((x) =>
                        x.sender === "human_agent" && x.direction === msg.direction &&
                        (x.text || "") === msg.text &&
                        Math.abs(new Date(x.created_at).getTime() - tMs) < 15_000))
                        return m;
                }
                // Secondary dedup: audio replies broadcast before the DB row is
                // committed get a crypto.randomUUID() id that never matches the
                // real DB id on the next poll. Guard with media_url + direction
                // within a 15-second window.
                if (msg.media_url) {
                    const tMs = new Date(msg.created_at).getTime();
                    if (
                        existing.some(
                            (x) =>
                                mediaKey((x as any).media_url) === mediaKey(msg.media_url) &&
                                x.direction === msg.direction &&
                                Math.abs(new Date(x.created_at).getTime() - tMs) < 15_000,
                        )
                    )
                        return m;
                }
                // The saved form of a reply this screen just sent replaces the
                // optimistic bubble drawn for it — never a second bubble beside it.
                return { ...m, [activeConvId]: [...retireOptimistic(existing, [msg]), msg] };
            });
        }
        if (
            event.type === "voice_transcript" &&
            event.conversationId === activeConvId &&
            event.id
        ) {
            // A voice note's words (or why it couldn't be heard) — patch the
            // bubble in place.
            setMessages((m) => {
                const existing = m[activeConvId] ?? [];
                let changed = false;
                const next = existing.map((x) => {
                    if (String(x.id) !== String(event.id)) return x;
                    changed = true;
                    return {
                        ...x,
                        transcript_status: event.transcriptStatus ?? x.transcript_status,
                        transcript_note: event.transcriptNote ?? null,
                        transcript_lang: event.transcriptLang ?? x.transcript_lang,
                        ...(typeof event.text === "string" ? { text: event.text } : {}),
                        ...(event.translation
                            ? { translation: event.translation, translated_from: event.translatedFrom ?? null }
                            : {}),
                    };
                });
                return changed ? { ...m, [activeConvId]: next } : m;
            });
        }
        if (
            event.type === "translations" &&
            event.conversationId === activeConvId &&
            Array.isArray(event.items)
        ) {
            // The background translator finished for this thread — attach the
            // gray English lines to their bubbles in place.
            setMessages((m) => {
                const existing = m[activeConvId] ?? [];
                const byId = new Map<string, any>(
                    event.items.map((t: any) => [String(t.id), t] as [string, any]),
                );
                let changed = false;
                const next = existing.map((x) => {
                    const t = byId.get(String(x.id));
                    if (!t || x.translation) return x;
                    changed = true;
                    return { ...x, translation: t.text ?? null, translated_from: t.lang ?? null };
                });
                return changed ? { ...m, [activeConvId]: next } : m;
            });
        }
        if (
            event.type === "intercept_changed" &&
            event.conversationId === activeConvId
        ) {
            // Inject a live system-event bubble into the thread so agents
            // see mode changes (escalations, pickups, releases, transfers)
            // without waiting for the next full thread reload.
            const sysEvt = buildSystemEventFromWs(event);
            if (sysEvt) {
                setMessages((m) => {
                    const existing = m[activeConvId] ?? [];
                    // Avoid injecting a duplicate live pill:
                    // - If a live-evt entry with the same kind already exists
                    //   (WS fired twice), skip it.
                    // - DB-loaded events have ids like "evt-<uuid>" and are
                    //   kept; they replace the temporary live-evt on next poll.
                    const alreadyLive = existing.some(
                        (x) =>
                            x.id?.startsWith("live-evt-") &&
                            x.event_kind === sysEvt.event_kind,
                    );
                    if (alreadyLive) return m;
                    // Drop any previous live-evt for this kind so the new one
                    // (with the latest reason / agent name) takes its place.
                    const filtered = existing.filter(
                        (x) =>
                            !(x.id?.startsWith("live-evt-") &&
                              x.event_kind === sysEvt.event_kind),
                    );
                    return { ...m, [activeConvId]: [...filtered, sysEvt] };
                });
            }
        }
        if (
            (event.type === "call_update" || event.type === "call_ended" || event.type === "incoming_call"
             || event.type === "call_answered") &&
            activeConvId
        ) {
            // A call with this customer rang, was answered, ended, or got its
            // summary: refresh the first page quietly (merged — older pages,
            // the scroll position and the reply box all stay as they are).
            const wa = String((event.type === "call_update" ? event.call?.wa_id
                : event.type === "incoming_call" ? event.from : null) ?? "").replace(/^\+/, "");
            const person = event.type === "call_update" ? event.call?.person_id ?? null : event.person_id ?? null;
            const callId = event.call_id ?? event.call?.call_id ?? null;
            // A Messenger call carries the PSID (external_id / incoming_call.from).
            const evMessenger = (event.type === "call_update" ? event.call?.channel : event.channel) === "messenger";
            const psid = evMessenger ? String((event.type === "call_update" ? event.call?.external_id
                : event.external_id ?? event.from) ?? "") : "";
            const account = !evMessenger ? (event.type === "call_update" ? event.call?.external_id
                : event.external_id ?? event.from) : null;
            const mine = !!activeConv && (
                (!evMessenger && !!wa && (wa === activeConv.wa_id || (activeConv.channel === "whatsapp" && wa === activeConv.external_id)))
                || (!!account && activeConv.channel === "whatsapp" && account === activeConv.external_id)
                || (!!psid && (activeConv.channel === "messenger" || activeConv.channel === "facebook") && psid === activeConv.external_id)
                || (!!person && person === activeConv.person_id));
            const known = !!callId && (messages[activeConvId] ?? []).some(
                (m) => m.call?.call_id === callId);
            if (mine || known) {
                const convId = activeConvId;
                if (callRefreshTimer.current) clearTimeout(callRefreshTimer.current);
                callRefreshTimer.current = setTimeout(() => {
                    loadMessages(convId, true);
                    invalidateConversationCallHistory(queryClient, convId);
                }, 700);
            }
        }
        if (
            event.type === "history_cleared" && event.conversationId
        ) {
            // Whichever chat it is: what is held for it, and any read still
            // on its way for it, is from before the clear.
            historyCleared(event.conversationId);
            if (event.conversationId === activeConvId)
                onToast(`History cleared by ${event.clearedBy}`);
        }
    });

    const readTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
    useEffect(() => () => { if (readTimer.current) clearTimeout(readTimer.current); }, []);

    const handleSelectConv = (id: string, markRead = true) => {
        setPaymentSelection(undefined);
        setActivitySource(undefined);
        opening.current++;
        closeActivity();
        setHeadMenu(false);
        setInspecting(true);
        // Snapshot the unread count before clearing it so we can show the divider
        const conv = conversations.find((c) => c.id === id);
        if (conv && conv.unread > 0) {
            setUnreadSnapshot((prev) => ({ ...prev, [id]: conv.unread }));
        }
        // Opening a chat READS it, for the whole team: its row and its share
        // of every badge drop now, and the server keeps it read (owner,
        // 2026-11-04). Without the inbox hook, clear the row locally.
        if (markRead && inbox) inbox.markRead(id);
        else if (markRead && conv && conv.unread > 0)
            setConversations((prev) => prev.map((c) => (c.id === id ? { ...c, unread: 0 } : c)));
        setNoChat(null);
        setCallHistory(null);
        setActiveConvId(id);
        loadMessages(id);
        if (isMobile) setMobilePanel("thread");
    };

    // ── Actions ───────────────────────────────────────────────────────────────

    // Exactly-once click semantics for the conversation controls: while one
    // action is in flight every control is disabled and the pressed button
    // shows a spinner — a double-tap on a slow connection must never fire the
    // API twice (each duplicate used to journal a second timeline row and
    // re-notify the whole team; the server is idempotent now too, belt AND
    // braces).
    const [convBusy, setConvBusy] = useState<"" | "intercept" | "release" | "pause" | "handover" | "handover-yes" | "handover-no">("");

    const intercept = async (convId: string) => {
        if (convBusy) return false;
        setConvBusy("intercept");
        try {
            const out = (await conversationsApi.intercept(convId)) as { taken_over_from?: string };
            refetchConversations?.();
            if (activeConvId === convId) retryActivity(n => n + 1);
            onToast(out?.taken_over_from
                ? `You took over from ${out.taken_over_from} — the team has been told`
                : "Conversation claimed — you now control replies");
            return true;
        } catch (err: any) {
            if (err?.message?.includes("409")) {
                onToast("Someone else has this chat — ask them to release it, or ask the super admin", "error");
            } else {
                onToast("Failed to claim conversation", "error");
            }
            return false;
        } finally {
            setConvBusy("");
        }
    };

    // Ask the colleague holding this chat to hand it over (they accept or keep it).
    const askHandover = async (convId: string) => {
        if (convBusy) return false;
        setConvBusy("handover");
        try {
            const out = await conversationsApi.askHandover(convId);
            refetchConversations?.();
            onToast(out?.already ? "You've already asked — waiting for their answer"
                                 : "Asked — they'll be told to hand it over or keep it");
            return true;
        } catch (err: any) {
            onToast(String(err?.message ?? "").replace(/^.*?:\s*/, "") || "Couldn't send the request", "error");
            return false;
        } finally {
            setConvBusy("");
        }
    };

    const answerHandover = async (convId: string, requestId: string, give: boolean) => {
        if (convBusy) return;
        setConvBusy(give ? "handover-yes" : "handover-no");
        try {
            await (give ? conversationsApi.acceptHandover(convId, requestId)
                        : conversationsApi.declineHandover(convId, requestId));
            refetchConversations?.();
            loadMessages(convId, true);
            onToast(give ? "Handed over" : "You're keeping this chat — they've been told");
        } catch (err: any) {
            onToast(String(err?.message ?? "").replace(/^.*?:\s*/, "") || "Couldn't answer the request", "error");
        } finally {
            setConvBusy("");
        }
    };

    const release = async (convId: string) => {
        if (convBusy) return;
        setConvBusy("release");
        try {
            await conversationsApi.release(convId);
            refetchConversations?.();
            onToast("Conversation released back to Neema");
        } catch {
            onToast("Failed to release", "error");
        } finally {
            setConvBusy("");
        }
    };

    const pauseConv = async (convId: string) => {
        if (convBusy) return;
        setConvBusy("pause");
        try {
            await conversationsApi.pause(convId);
            refetchConversations?.();
            onToast("Paused — Neema holds all replies until you resume");
        } catch (err: any) {
            if (err?.message?.includes("409")) {
                onToast("Someone else has this chat — ask them to release it, or ask the super admin", "error");
            } else {
                onToast("Failed to pause", "error");
            }
        } finally {
            setConvBusy("");
        }
    };

    const transfer = async (conversationId: string, agentId: string) => {
        if (convBusy) return false;
        setConvBusy("release");
        try {
            await conversationsApi.transfer(conversationId, agentId);
            setTransferModal(undefined);
            refetchConversations?.();
            if (activeConvId === conversationId) retryActivity(n => n + 1);
            const agent = agents.find((a) => a.id === agentId);
            onToast(`Transferred to ${agent?.name ?? "agent"}`);
            return true;
        } catch {
            onToast("Failed to transfer", "error");
            return false;
        } finally {
            setConvBusy("");
        }
    };

    // The customer's detected language for the open thread — read for free
    // from the translations already cached on inbound rows.
    const threadLang = useMemo(() => {
        const list = activeConvId ? (messages[activeConvId] ?? []) : [];
        for (let i = list.length - 1; i >= 0; i--) {
            const m = list[i];
            if (m.direction === "inbound" && m.translated_from) return m.translated_from;
        }
        return null;
    }, [messages, activeConvId]);
    const txOn = activeConvId ? (txMode[activeConvId] ?? !!threadLang) : false;

    // Samsung-keyboard-style live preview: pause typing → see what will be
    // sent in the customer's language. Debounced; the send path reuses the
    // preview when it still matches, so nothing is translated twice.
    useEffect(() => {
        if (!txOn || !activeConvId) { setTxPreview(null); return; }
        const t = replyText.trim();
        if (t.length < 2) { setTxPreview(null); return; }
        const h = setTimeout(async () => {
            try {
                setTxBusy(true);
                const res = await conversationsApi.translateReply(activeConvId, t);
                if (res.text && res.text.trim() && res.text.trim() !== t)
                    setTxPreview({ src: t, text: res.text, lang: res.lang ?? null });
                else setTxPreview(null);
            } catch {
                setTxPreview(null);          // fail open — English still sends
            } finally {
                setTxBusy(false);
            }
        }, 700);
        return () => clearTimeout(h);
    }, [replyText, txOn, activeConvId]);

    const sendReply = async () => {
        if (!replyText.trim() || !activeConvId) return;
        // One press, one message: Enter held down, a double tap, or Enter
        // while a translation is still being fetched must not send twice.
        if (sendingRef.current) return;
        if (window24?.mode === "closed") {
            onToast(window24.reason || "Outside the messaging window — send an approved template instead", "warning");
            return;
        }
        sendingRef.current = true;
        setSending(true);
        // Prepend the cross-channel quote so the customer sees what we're answering.
        // Same-channel reply → a native threaded reply (reply_to id). A quote from
        // ANOTHER channel can't be threaded, so it rides as a text prefix (as before).
        const sameChannel = !!quoted && quoted.channel === (activeConv?.channel || "whatsapp");
        const replyToId = sameChannel ? quoted?.msgId : undefined;
        const q = quoted && !sameChannel
            ? `↩ Re (${CHANNEL_CONFIG[quoted.channel as Channel]?.label ?? quoted.channel}): "${quoted.text.slice(0, 180)}"\n\n`
            : "";
        const text = q + replyText;
        // Toggle ON → what the customer receives is their language; the
        // English original rides along and renders as the gray line under the
        // sent bubble. Any failure falls open to sending the English as-is.
        let sendText = text;
        let extras: { original_text?: string; original_lang?: string } | undefined;
        if (txOn) {
            try {
                const src = text.trim();
                const tx = txPreview && txPreview.src === src
                    ? txPreview
                    : await conversationsApi.translateReply(activeConvId, src);
                if (tx?.text && tx.text.trim() && tx.text.trim() !== src) {
                    sendText = tx.text;
                    extras = { original_text: src,
                               original_lang: tx.lang ?? undefined };
                }
            } catch { /* fail open */ }
        }
        try {
            const optimisticMsg: Message = {
                id: `optimistic-${Date.now()}`,
                direction: "outbound",
                sender: "human_agent",
                text: sendText,
                translation: extras?.original_text ?? undefined,
                translated_from: extras?.original_lang ?? undefined,
                created_at: new Date().toISOString(),
                reply_to: replyToId && quoted
                    ? { id: replyToId, text: quoted.text, sender: quoted.sender ?? null,
                        media_type: quoted.mediaType ?? null, media_url: quoted.mediaUrl ?? null }
                    : null,
            };
            setMessages((m) => ({
                ...m,
                [activeConvId]: [...(m[activeConvId] ?? []), optimisticMsg],
            }));
            setReplyText("");
            setQuoteDraft(current => current === quoted ? null : current);
            setTxPreview(null);
            const res: any = await conversationsApi.sendReply(
                activeConvId, sendText, replyToId, extras);
            // The server answers 200 with {ok:false, error} when DELIVERY
            // failed (Graph refused, window closed, page token) — swallowing
            // that made a failed send vanish silently: no bubble, no toast,
            // no clue (the Mukami case, 2026-08-19). Surface it as a failure.
            if (res && res.ok === false) {
                throw new Error(res.error || "Couldn't send the reply");
            }
            const epoch = epochOf(activeConvId);
            const msgs = await conversationsApi.messages(activeConvId, { limit: THREAD_PAGE });
            if (epoch === epochOf(activeConvId))
                setMessages((m) => ({ ...m, [activeConvId]: mergeThread(m[activeConvId] ?? [], msgs) }));
            refetchConversations?.();
        } catch (err: any) {
            setMessages((m) => ({
                ...m,
                [activeConvId]: (m[activeConvId] ?? []).filter(
                    (msg) => !msg.id?.startsWith("optimistic-"),
                ),
            }));
            setReplyText(text);
            onToast(err?.message?.slice(0, 160) || "Failed to send message", "error");
        } finally {
            sendingRef.current = false;
            setSending(false);
        }
    };

    // An emoji goes in where the caret is (replacing a selection), like any
    // keyboard — and the caret lands after it.
    const insertEmoji = (emoji: string) => {
        const el = composerRef.current;
        const { text, caret } = insertAtCursor(replyText, emoji, el?.selectionStart ?? replyText.length, el?.selectionEnd ?? replyText.length);
        setReplyText(text);
        requestAnimationFrame(() => {
            if (!el) return;
            el.focus();
            el.setSelectionRange(caret, caret);
            el.style.height = "auto";
            el.style.height = Math.min(el.scrollHeight, 132) + "px";
        });
    };

    // A recorded voice note: the API turns it into the channel's own format.
    const sendVoice = async () => {
        if (!voice.file || !activeConvId || sendingRef.current) return;
        sendingRef.current = true;
        setSendingVoice(true);
        try {
            const msg = await conversationsApi.uploadMedia(activeConvId, voice.file, undefined, { voice: true });
            setMessages((m) => ({ ...m, [activeConvId]: [...(m[activeConvId] ?? []), msg] }));
            voice.reset();
            refetchConversations?.();
        } catch (err: any) {
            onToast(`Voice note not sent: ${err?.message?.slice(0, 140) ?? "failed"}`, "error");
        } finally {
            sendingRef.current = false;
            setSendingVoice(false);
        }
    };

    const openPicker = (kind: AttachKind) => {
        setAttachOpen(false);
        setAttachAccept(kind.accept);
        // The accept list changes before the click, so the OS dialog shows
        // only that kind (photos & videos / documents / audio).
        requestAnimationFrame(() => fileInputRef.current?.click());
    };

    // Start replying to a specific message (from the Reply button or a swipe).
    // A pure image message (no text) is quotable too — like WhatsApp.
    const beginReplyTo = (msg: Message) => {
        const mediaUrl = (msg as any).media_url as string | undefined;
        const mediaType = (msg as any).media_type as string | undefined;
        if (!(msg.text || "").trim() && !mediaUrl) return;
        setQuoteDraft({
            conversationId: activeConvId,
            personId: activeConv?.person_id,
            msgId: msg.id,
            sender: msg.sender,
            text: (msg.text || "").replace(/^\[comment\]\s*/, "").slice(0, 300),
            channel: activeConv?.channel || "whatsapp",
            mediaUrl: mediaType === "image" ? mediaUrl : undefined,
            mediaType,
        });
    };

    // Swipe a bubble left→right (like WhatsApp) to reply to it — touch devices.
    const swipeStart = useRef<{ x: number; y: number } | null>(null);
    const makeSwipeHandlers = (msg: Message) => ({
        onTouchStart: (e: React.TouchEvent) => {
            const t = e.touches[0];
            swipeStart.current = { x: t.clientX, y: t.clientY };
        },
        onTouchEnd: (e: React.TouchEvent) => {
            const s = swipeStart.current;
            swipeStart.current = null;
            if (!s) return;
            const t = e.changedTouches[0];
            const dx = t.clientX - s.x;
            const dy = t.clientY - s.y;
            if (dx > 55 && Math.abs(dy) < 40) beginReplyTo(msg);
        },
    });

    const approveDraft = async () => {
        if (!activeConvId) return;
        const textToSend = draftText;
        try {
            const optimisticMsg: Message = {
                id: `optimistic-${Date.now()}`,
                direction: "outbound",
                sender: "ai",
                text: textToSend,
                created_at: new Date().toISOString(),
            };
            setMessages((m) => ({
                ...m,
                [activeConvId]: [...(m[activeConvId] ?? []), optimisticMsg],
            }));
            setDraftVisible(false);
            setDraftExpanded(false);
            setDraftText("");
            setDraftEditing(false);
            await conversationsApi.approveDraft(
                activeConvId,
                textToSend || undefined,
            );
            const epoch = epochOf(activeConvId);
            const msgs = await conversationsApi.messages(activeConvId);
            if (epoch === epochOf(activeConvId))
                setMessages((m) => ({ ...m, [activeConvId]: msgs }));
            refetchConversations?.();
            onToast("Neema's draft approved & sent");
        } catch {
            setMessages((m) => ({
                ...m,
                [activeConvId]: (m[activeConvId] ?? []).filter(
                    (msg) => !msg.id?.startsWith("optimistic-"),
                ),
            }));
            setDraftVisible(true);
            setDraftExpanded(true);
            setDraftText(textToSend);
            onToast("Failed to approve draft", "error");
        }
    };

    const generateDraft = async () => {
        if (!activeConvId) return;
        setGeneratingDraft(true);
        try {
            const res = await conversationsApi.generateDraft(activeConvId);
            if (res.draft) {
                setDraftText(res.draft);
                setDraftVisible(true);
                setDraftExpanded(true); // agent requested it — open immediately
                setDraftEditing(false);
                onToast("Draft generated");
            }
        } catch {
            onToast("Failed to generate draft", "error");
        } finally {
            setGeneratingDraft(false);
        }
    };

    const closeConv = async (convId: string) => {
        try {
            await conversationsApi.close(convId);
            refetchConversations?.();
            onToast("Conversation closed");
        } catch {
            onToast("Failed to close conversation", "error");
        }
    };

    // ── Media actions ─────────────────────────────────────────────────────────

    const ACCEPT_TYPES =
        "image/jpeg,image/png,image/webp,image/gif," +
        "application/pdf,application/msword," +
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document," +
        "application/vnd.ms-excel," +
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet," +
        "video/mp4,video/3gpp,video/quicktime,video/hevc,video/x-m4v,.mov,.hevc," +
        "audio/ogg,audio/aac,audio/mpeg";

    // Per-type ceilings enforced BEFORE upload. Images over the WhatsApp 5 MB
    // cap get compressed in-browser (below); videos are accepted up to 150 MB —
    // the server transcodes them to WhatsApp's 16 MB H.264 MP4 (like the
    // WhatsApp app itself does on send). Audio/documents match hard limits.
    const MB = 1024 * 1024;
    const MAX_IMAGE_BYTES = 5 * MB;      // WhatsApp image limit
    const MAX_VIDEO_BYTES = 150 * MB;    // raw phone clip — server transcodes down
    const MAX_AUDIO_BYTES = 16 * MB;     // WhatsApp audio limit
    const MAX_DOC_BYTES = 18 * MB;

    const isVideoFile = (f: File) =>
        f.type.startsWith("video/") || /\.(mov|hevc|mp4|m4v|3gp)$/i.test(f.name);

    const limitFor = (file: File): { bytes: number; label: string } => {
        if (file.type.startsWith("image/")) return { bytes: MAX_IMAGE_BYTES, label: "5 MB" };
        if (isVideoFile(file)) return { bytes: MAX_VIDEO_BYTES, label: "150 MB" };
        if (file.type.startsWith("audio/")) return { bytes: MAX_AUDIO_BYTES, label: "16 MB" };
        return { bytes: MAX_DOC_BYTES, label: "18 MB" };
    };

    // WhatsApp never rejects a normal photo — it downscales and re-encodes it.
    // Same here: an oversized image is resized to max 2048px on its long side
    // and saved as JPEG, stepping quality down until it fits the 5 MB Cloud API
    // limit. Animated GIFs can't be re-encoded on a canvas (they'd freeze), so
    // they keep the hard limit; so do videos/documents.
    const compressImage = async (file: File): Promise<File | null> => {
        try {
            const bitmap = await createImageBitmap(file);
            const MAX_SIDE = 2048;
            const scale = Math.min(1, MAX_SIDE / Math.max(bitmap.width, bitmap.height));
            const w = Math.max(1, Math.round(bitmap.width * scale));
            const h = Math.max(1, Math.round(bitmap.height * scale));
            const canvas = document.createElement("canvas");
            canvas.width = w;
            canvas.height = h;
            const ctx = canvas.getContext("2d");
            if (!ctx) return null;
            ctx.drawImage(bitmap, 0, 0, w, h);
            bitmap.close?.();
            for (const q of [0.85, 0.7, 0.55, 0.4]) {
                const blob: Blob | null = await new Promise((r) => canvas.toBlob(r, "image/jpeg", q));
                if (blob && blob.size <= MAX_IMAGE_BYTES) {
                    const name = file.name.replace(/\.[^.]+$/, "") + ".jpg";
                    return new File([blob], name, { type: "image/jpeg" });
                }
            }
            return null;
        } catch {
            return null;
        }
    };

    const handleFileSelect = async (e: React.ChangeEvent<HTMLInputElement>) => {
        const picked = Array.from(e.target.files ?? []);
        if (fileInputRef.current) fileInputRef.current.value = ""; // allow re-pick same file
        if (!picked.length) return;

        const accepted: MediaItem[] = [];
        for (let file of picked) {
            const { bytes, label } = limitFor(file);
            if (file.size > bytes) {
                const compressible = file.type.startsWith("image/") && file.type !== "image/gif";
                const smaller = compressible ? await compressImage(file) : null;
                if (!smaller) {
                    onToast(`${file.name} is too large (max ${label})`, "error");
                    continue;
                }
                file = smaller;              // silently fitted, like WhatsApp
            }
            accepted.push({
                id: `${file.name}-${file.size}-${file.lastModified}-${Math.random().toString(36).slice(2, 8)}`,
                file,
                previewUrl: file.type.startsWith("image/") ? URL.createObjectURL(file) : null,
                caption: "",
            });
        }
        if (accepted.length) setMediaItems((prev) => [...prev, ...accepted]);
    };

    const updateMediaCaption = (id: string, caption: string) => {
        setMediaItems((prev) => prev.map((it) => (it.id === id ? { ...it, caption } : it)));
    };

    const removeMediaItem = (id: string) => {
        setMediaItems((prev) => {
            const gone = prev.find((it) => it.id === id);
            if (gone?.previewUrl) URL.revokeObjectURL(gone.previewUrl);
            return prev.filter((it) => it.id !== id);
        });
    };

    const clearMediaAttachment = () => {
        setMediaItems((prev) => {
            prev.forEach((it) => it.previewUrl && URL.revokeObjectURL(it.previewUrl));
            return [];
        });
        if (fileInputRef.current) fileInputRef.current.value = "";
    };

    const sendMedia = async () => {
        if (!mediaItems.length || !activeConvId || sendingRef.current) return;
        sendingRef.current = true;
        setUploadingMedia(true);
        const sent: Message[] = [];
        let failed = 0;
        try {
            // Send sequentially; each file carries its OWN caption (or none).
            for (let i = 0; i < mediaItems.length; i++) {
                try {
                    const msg = await conversationsApi.uploadMedia(
                        activeConvId,
                        mediaItems[i].file,
                        mediaItems[i].caption.trim() || undefined,
                    );
                    sent.push(msg);
                } catch (err: any) {
                    failed++;
                    onToast(
                        `${mediaItems[i].file.name}: ${err?.message ?? "failed"}`,
                        "error",
                    );
                }
            }
            if (sent.length) {
                setMessages((m) => ({
                    ...m,
                    [activeConvId]: [...(m[activeConvId] ?? []), ...sent],
                }));
                clearMediaAttachment();
                refetchConversations?.();
                onToast(
                    failed
                        ? `Sent ${sent.length}, ${failed} failed`
                        : sent.length > 1
                          ? `${sent.length} files sent`
                          : "Media sent",
                    failed ? "error" : "success",
                );
            }
        } finally {
            sendingRef.current = false;
            setUploadingMedia(false);
        }
    };

    // ── Filters ───────────────────────────────────────────────────────────────

    // All derived list data is memoized: this component re-renders on every
    // keystroke in the reply box and every websocket event, and recomputing
    // these (especially the O(n log n) Date-allocating sort) inline made the
    // names list stutter while scrolling.
    // Badges are counted by the SERVER over every conversation. Counted here,
    // over a paged list, they would be counts of one page. The chips and the
    // Unread tab count unread CHATS (inbox rows), not messages.
    const summary = inbox?.summary ?? null;
    useEffect(() => { setPanelFacts(undefined); }, [currentAgentId, canSeePayments, activeConv?.id, activeConv?.person_id, profileDrawer]);
    const payments = usePayments(canSeePayments ? currentAgentId : undefined, paymentView);
    const evidence = useMemo(() => canSeePayments && activeConv && !payments.error
        ? threadEvidence(payments, activeConv.id, activeConv.person_id) : [],
        [canSeePayments, activeConv, payments.error, payments.pending, payments.paid]);
    const partialEvidence = !!(payments.incomplete || payments.more || payments.loading);
    const claims = useMemo(() => new Set(payments.pending.map(p=>p.conversation_id)), [payments.pending]);
    const channelCounts = useMemo(() => CHANNEL_TABS.reduce<Record<string, number>>(
        (acc, tab) => {
            // Unread CHATS, not messages (owner, 2026-11-04: "if there are 5
            // chats that are not open, it should say 5").
            if (summary?.unread_chats) {
                acc[tab.id] = summary.unread_chats[tab.id] ?? 0;
                return acc;
            }
            const unread = conversations.filter((c) => c.unread > 0 && (tab.id === "all" || c.channel === tab.id));
            acc[tab.id] = tab.id === "all"
                ? new Set(unread.map((c) => c.person_id || c.id)).size
                : unread.length;
            return acc;
        },
        {},
    ), [conversations, summary]);

    // Collect all unique tags across all conversations for the tag filter UI
    // Every tag in use — not just those on the rows loaded so far.
    const allTags = useMemo(() => summary?.tags ?? (Array.from(
        new Set(conversations.flatMap((c) => (c as any).tags ?? [])),
    ).sort() as string[]), [conversations, summary]);

    // ── Filters run on the SERVER ─────────────────────────────────────────────
    // Each change starts that filter's own paged list; search waits for a
    // pause in typing so every keystroke is not a query.
    // Before paint: the tab's own client filter has already changed, and a
    // frame of the old list's rows under the new tab reads as an empty inbox.
    const setInboxFilters = inbox?.setFilters;
    useLayoutEffect(() => {
        setInboxFilters?.({
            tab: readFilter, owner: filterOwner, queue: work,
            channel: phoneSearch && searchAllChannels ? "all" : channelTab,
            mode: phoneSearch ? "all" : interceptFilter,
            tag: phoneSearch || tagFilter === "all" ? null : tagFilter,
        });
    }, [setInboxFilters, readFilter, filterOwner, work, channelTab, interceptFilter, tagFilter, phoneSearch, searchAllChannels]);
    useEffect(() => {
        if (!setInboxFilters) return;
        const t = window.setTimeout(() => setInboxFilters({ q: searchQ }), 300);
        return () => window.clearTimeout(t);
    }, [setInboxFilters, searchQ]);
    const visibleIds = inbox?.visibleIds;

    // Tell the inbox which thread is open, so every refresh keeps its row
    // current even when it is not on page one.
    const watchInbox = inbox?.watch;
    useEffect(() => { watchInbox?.(activeConvId || null); }, [watchInbox, activeConvId]);

    // Next page when the list nears its end. And if a page does not fill the
    // pane at all there is nothing to scroll, so top it up once rendered.
    const listRef = useRef<HTMLDivElement>(null);
    const loadMoreInbox = inbox?.moreError ? undefined : inbox?.loadMore;
    const onListScroll = useCallback(() => {
        const el = listRef.current;
        if (!el) return;
        const top = Math.max(0, el.scrollTop);
        if (el.scrollHeight - top - el.clientHeight < 400) loadMoreInbox?.();
    }, [loadMoreInbox]);
    const inboxHasMore = inbox?.hasMore ?? false;
    const inboxLoadingMore = inbox?.loadingMore ?? false;
    useEffect(() => {
        const el = listRef.current;
        if (!el || !loadMoreInbox || !inboxHasMore || inboxLoadingMore || (phoneSearch && !searchQ.trim())) return;
        if (el.scrollHeight <= el.clientHeight + 40) loadMoreInbox();
    }, [loadMoreInbox, inboxHasMore, inboxLoadingMore, visibleIds, phoneSearch, searchQ]);

    const filteredConvs = useMemo(() => conversations
        .filter((c) => {
            // The current filters' server pages decide WHO is listed. The checks
            // below then show each person's qualifying threads, exactly as they
            // did over the full list. Returning is evaluated across all linked channels.
            if (visibleIds && !visibleIds.has(c.id)) return false;
            if (!(phoneSearch && searchAllChannels) && channelTab !== "all" && c.channel !== channelTab) return false;
            // Tag filter: only show conversations whose customer has the selected tag
            if (!phoneSearch && tagFilter !== "all") {
                const convTags: string[] = (c as any).tags ?? [];
                if (!convTags.includes(tagFilter)) return false;
            }
            if (
                !phoneSearch && interceptFilter !== "all" &&
                c.intercept_mode !== interceptFilter
            )
                return false;
            if (readFilter === "returning" && (inbox?.filters.tab !== "returning" || !visibleIds)) return false;
            if (filterOwner !== "all" && c.intercept_mode !== "human") return false;
            if (filterOwner === "team" && (!c.assigned_agent_id || c.assigned_agent_id === currentAgentId)) return false;
            if (filterOwner === "waiting" && c.assigned_agent_id) return false;
            // A read event can clear a request for help while a follow-up remains due.
            if (work === "attention") {
                if (inbox?.filters.queue !== work || summary?.attention == null) return false;
                const needsReply = c.unread > 0 && c.intercept_mode === "human" &&
                    (!c.assigned_agent_id || c.assigned_agent_id === currentAgentId);
                if (!needsReply && !c.follow_up_due) return false;
            }
            // "Yours" — held by a human AND that human is me.
            if (filterOwner === "yours" &&
                !(c.intercept_mode === "human" && c.assigned_agent_id === currentAgentId))
                return false;
            // Paged: the server searched every conversation (names, phone,
            // everything said). Only without it does the browser search itself.
            if (
                !visibleIds &&
                searchQ &&
                !c.name?.toLowerCase().includes(searchQ.toLowerCase()) &&
                !c.last_message?.toLowerCase().includes(searchQ.toLowerCase())
            )
                return false;
            return true;
        })
        .sort((a, b) => {
            // Sort by the most recent activity — inbound OR outbound — falling
            // back to created_at so brand-new conversations surface correctly.
            const aTime = a.last_message_at
                ? new Date(a.last_message_at).getTime()
                : a.created_at
                  ? new Date(a.created_at).getTime()
                  : 0;
            const bTime = b.last_message_at
                ? new Date(b.last_message_at).getTime()
                : b.created_at
                  ? new Date(b.created_at).getTime()
                  : 0;
            return bTime - aTime;
        }), [conversations, visibleIds, channelTab, tagFilter, interceptFilter, readFilter, filterOwner, work, inbox?.filters.queue, inbox?.filters.tab, summary, searchQ,
             currentAgentId, phoneSearch, searchAllChannels]);

    // ── Collapse siblings into one row per person ─────────────────────────────
    // Conversations sharing a person_id are the SAME customer across channels
    // (Doctors West on Facebook + Messenger + WhatsApp). filteredConvs is already
    // sorted newest-first, so the first occurrence of each person is the
    // representative row; the rest become channel chips on it. A conversation
    // with no person_id stands alone. On a specific channel tab there's nothing
    // to collapse, so grouping only changes the "All" view.
    const groupedConvs = useMemo(() => {
        const repByPerson = new Map<string, Conversation>();
        const siblings = new Map<string, Conversation[]>();
        const order: Conversation[] = [];
        for (const c of filteredConvs) {
            const pid = c.person_id;
            if (!pid) {
                order.push(c);
                siblings.set(c.id, [c]);
                continue;
            }
            if (!repByPerson.has(pid)) {
                repByPerson.set(pid, c);
                order.push(c);
                siblings.set(c.id, [c]);
            } else {
                siblings.get(repByPerson.get(pid)!.id)!.push(c);
            }
        }
        return order.map((rep) => {
            const sibs = (siblings.get(rep.id) ?? [rep])
                .slice()
                .sort((a, b) => CHAN_ORDER.indexOf(a.channel) - CHAN_ORDER.indexOf(b.channel));
            return {
                rep,
                siblings: sibs,
                unread: sibs.reduce((n, s) => n + (s.unread || 0), 0),
                lastAt: sibs.reduce<string | null>(
                    (m, s) => (s.last_message_at && (!m || s.last_message_at > m) ? s.last_message_at : m),
                    null,
                ),
            };
        });
    }, [filteredConvs]);

    // ── Bulk selection ────────────────────────────────────────────────────────
    // Picking up ten threads is one click each; handing them back was ten more.
    // Selection mode turns the list into a checklist so a whole shift's worth of
    // conversations goes back to Neema in one action. A row is a PERSON, so
    // releasing it releases every channel they're held on.
    const rowKeyOf = useCallback(
        (g: { rep: Conversation }) => g.rep.person_id ?? g.rep.id, []);

    const heldIdsOf = useCallback(
        (g: { siblings: Conversation[] }) =>
            g.siblings.filter((s) => s.intercept_mode === "human").map((s) => s.id), []);

    const exitSelect = useCallback(() => {
        setSelectMode(false);
        setSelected(new Set());
        anchorRow.current = null;
    }, []);

    // How many conversations the Release button would actually act on — a row
    // that is already with Neema is selectable but costs nothing.
    const selectedHeldIds = useMemo(() => {
        const out: string[] = [];
        for (const g of groupedConvs) {
            if (selected.has(rowKeyOf(g))) out.push(...heldIdsOf(g));
        }
        return out;
    }, [groupedConvs, selected, rowKeyOf, heldIdsOf]);

    const toggleRow = useCallback((key: string, index: number, range = false) => {
        setSelected((prev) => {
            const next = new Set(prev);
            if (range && anchorRow.current !== null) {
                // Shift-click fills the span — the difference between releasing
                // a morning's worth of threads in one gesture or forty clicks.
                const [from, to] = anchorRow.current <= index
                    ? [anchorRow.current, index] : [index, anchorRow.current];
                for (let i = from; i <= to; i++) {
                    const g = groupedConvs[i];
                    if (g) next.add(rowKeyOf(g));
                }
            } else if (next.has(key)) {
                next.delete(key);
            } else {
                next.add(key);
            }
            return next;
        });
        anchorRow.current = index;
    }, [groupedConvs, rowKeyOf]);

    const selectedUnread = useMemo(() => [...new Set(groupedConvs
        .filter(row => selected.has(rowKeyOf(row)))
        .flatMap(row => row.siblings.filter(chat => chat.unread > 0).map(chat => chat.id)))],
        [groupedConvs, selected, rowKeyOf]);
    const markSelectionRead = async () => {
        if (bulkBusy || selectedUnread.length === 0) return;
        setBulkBusy(true);
        let failures = 0;
        try {
            for (let start = 0; start < selectedUnread.length; start += 12) {
                const batch = selectedUnread.slice(start, start + 12);
                const result = await Promise.allSettled(batch.map(id => conversationsApi.markRead(id)));
                const readIds = new Set(batch.filter((_, index) => result[index].status === "fulfilled"));
                setConversations(rows => rows.map(row => readIds.has(row.id) ? {...row, unread: 0} : row));
                failures += batch.length - readIds.size;
            }
            if (!failures) exitSelect();
            onToast(failures ? `Couldn’t mark ${failures} chats as read. Try again.` : "Marked as read",
                failures ? "error" : undefined);
            refetchConversations?.();
        } finally {
            setBulkBusy(false);
        }
    };

    const releaseSelected = useCallback(async () => {
        const ids = selectedHeldIds;
        if (!ids.length) {
            onToast("None of those are held by a human", "warning");
            return;
        }
        setBulkBusy(true);
        const results = await Promise.allSettled(ids.map((id) => conversationsApi.release(id)));
        const failed = results.filter((r) => r.status === "rejected").length;
        const ok = ids.length - failed;
        setBulkBusy(false);
        exitSelect();
        refetchConversations?.();
        if (failed) onToast(`Released ${ok} — ${failed} failed`, "error");
        else onToast(`${ok} conversation${ok === 1 ? "" : "s"} released back to Neema`);
    }, [selectedHeldIds, exitSelect, refetchConversations, onToast]);

    // Esc leaves selection, ⌘/Ctrl+A takes everything currently filtered — so
    // "Yours" + select-all + Release hands back a whole shift in three actions.
    useEffect(() => {
        if (!selectMode) return;
        const onKey = (e: KeyboardEvent) => {
            if (e.key === "Escape") { e.preventDefault(); exitSelect(); }
            else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "a") {
                e.preventDefault();
                setSelected(new Set(groupedConvs.map(rowKeyOf)));
            }
        };
        window.addEventListener("keydown", onKey);
        return () => window.removeEventListener("keydown", onKey);
    }, [selectMode, exitSelect, groupedConvs, rowKeyOf]);

    // Changing what the list shows clears the picks: a selection you can no
    // longer see is one you can't check before releasing it.
    // (selectMode is deliberately not a dependency — entering it via long-press
    // must not wipe the row that gesture just picked.)
    useEffect(() => {
        setSelected(new Set());
        anchorRow.current = null;
    }, [readFilter, channelTab, searchQ, tagFilter, queue, owner, interceptFilter]);

    // ── Render ────────────────────────────────────────────────────────────────

    const openPayment = async (id: string, profile = false, record?: PaymentEvidence) => {
        const request = ++opening.current;
        try {
            if (!conversations.some(c => c.id === id)) {
                const one = mapConversation(await conversationsApi.get(id));
                if (request !== opening.current || one.id !== id) return;
                setConversations(prev => prev.some(c => c.id === id) ? prev : [one, ...prev]);
            }
            handleSelectConv(id, !record);
            if (record) {
                setPaymentSelection({id, key: paymentKey(record)});
                setWorkspaceTab("profile");
            }
            if (profile) showProfile();
        } catch {
            if (request === opening.current) onToast("Could not open this conversation.", "error");
        }
    };
    const previewPayment = useRef(openPayment);
    previewPayment.current = openPayment;
    const previewScope = useRef("");
    useEffect(() => {
        if (!desktopPayments) {
            previewScope.current = "";
            return;
        }
        if (payments.error || payments.loading) return;
        if (queue === "pending" && paymentSelection) {
            const confirmed = payments.paid.find(row => matchesPaymentSelection(row, paymentSelection));
            if (confirmed) {
                if (channelTab !== "all" && confirmed.channel !== channelTab) setChannelTab("all");
                if (!paymentMatches(confirmed, "all", paymentSearch)) setPaymentSearch("");
                setQueue("paid");
                return;
            }
        }
        const scope = JSON.stringify([queue, channelTab, paymentSearch]);
        if (previewScope.current === scope) return;
        const rows = (queue === "paid" ? payments.paid : payments.pending)
            .filter(row => paymentMatches(row, channelTab, paymentSearch))
            .sort(paymentOrder(queue === "paid" ? "Dispatch first" : "Newest first"));
        if (rows.length) {
            previewScope.current = scope;
            if (!paymentSelection || !rows.some(row => matchesPaymentSelection(row, paymentSelection))) {
                const first = rows[0];
                void previewPayment.current(first.conversation_id, false, first);
            }
        } else {
            if (previewScope.current) {
                opening.current++;
                setPaymentSelection(undefined);
                setActiveConvId("");
            }
            previewScope.current = "";
        }
    }, [desktopPayments, payments.error, payments.loading, payments.pending, payments.paid,
        channelTab, paymentSearch, queue, paymentSelection]);

    const desktopActionQueue = !profileDrawer && work === "attention";
    const desktopRepeatQueue = !profileDrawer && queue === "returning" && canSeePayments;
    const desktopPreviewQueue = desktopActionQueue || desktopRepeatQueue;
    const firstPreviewId = desktopPreviewQueue ? groupedConvs[0]?.rep.id : undefined;
    const activeInPreviewQueue = desktopPreviewQueue &&
        groupedConvs.some(group => group.siblings.some(row => row.id === activeConvId));
    const selectPreview = useRef(handleSelectConv);
    selectPreview.current = handleSelectConv;
    useEffect(() => {
        if (firstPreviewId && !activeInPreviewQueue && !selectMode && fullChatId !== activeConvId) {
            setInboxReview(undefined);
            setFullChatId(undefined);
            selectPreview.current(firstPreviewId, false);
        }
    }, [firstPreviewId, activeInPreviewQueue, selectMode, fullChatId, activeConvId]);

    const chosenQueue: Queue = queue === "all" && owner === "yours" ? "yours" : queue;
    const choose = (next: Queue) => {
        opening.current++;
        if (next !== chosenQueue || next === "all") {
            setOwner(next === "yours" ? "yours" : "all"); setInterceptFilter("all");
            setTagFilter("all"); setShowFilters(false); setSearchQ(""); setPaymentSearch("");
            if (!phone) setChannelTab("all");
            setSelectMode(false); setSelected(new Set());
        }
        setInspecting(false);
        setInboxReview(undefined);
        setFullChatId(undefined);
        setPaymentSelection(undefined);
        setWorkspaceTab("profile");
        setMobileCrmOpen(false);
        setHeadMenu(false);
        setQueue(next === "yours" ? "all" : next);
        setMobilePanel("list");
    };
    const contacts = useContactConfirmations(currentAgentId, canConfirmContacts);
    const confirmations = canConfirmContacts && contacts.data?.enabled ? contacts.data : undefined;
    const contactReview = queue === "confirm" && !!confirmations && !phoneSearch;
    useEffect(() => {
        if (queue === "confirm" && (!canConfirmContacts || contacts.data?.enabled === false)) setQueue("all");
    }, [queue, canConfirmContacts, contacts.data?.enabled]);
    const tabProps = {queue: chosenQueue, choose, payments, allowed: canSeePayments, summary, phone,
        contacts: confirmations ? {count: confirmations.items.length, more: confirmations.more} : undefined};
    const dockChannels = phone;
    const canAssignConversation = (conversation: Conversation) => {
        const holder = conversation.intercept_mode === "human" ? conversation.assigned_agent_id : null;
        return canHandleConversations && (!holder || holder === currentAgentId || isSuperuser) &&
            (conversation.intercept_mode !== "human" || holder === currentAgentId || isAdminOrSuper);
    };
    const closePhoneSearch = () => {
        setSearchQ("");
        setSearchAllChannels(false);
        closeMobileSearch?.();
    };
    const scopeName = phoneSearch && searchAllChannels || channelTab === "all" ? "All channels" : CHANNEL_CONFIG[channelTab]?.label ?? channelTab;
    const channelBar = (
        <div className={sunrise.channels} role="group" aria-label="Channels">
                    {CHANNEL_TABS.map(({id, label, short}) => {
                        const title = id === "all" ? "All channels" : label;
                        const name = id === "all" ? title : title + " (" + short + ")";
                        const unread = paymentView || id === "all" ? 0 : channelCounts[id] ?? 0;
                        return <button key={id} data-source={id} aria-pressed={channelTab === id} onClick={() => setChannelTab(id)}
                            title={title} aria-label={unread > 0 ? name + ", " + unread + " unread" : name}>
                            <span className={sunrise.channelSlot}>{phone && id === "all" ? <PhoneInboxIcon name="grid"/> : <ChannelIcon channel={id}/>}</span>
                            {short}
                            {unread > 0 && <small title={unread + " unread"}>{unread > 99 ? "99+" : unread}</small>}
                        </button>;
                    })}
                    {phone ? <button type="button" className={sunrise.phoneDockMore} onClick={() => setMoreInboxOpen(open => !open)}
                        aria-expanded={moreInboxOpen} aria-label="More inbox options"><PhoneInboxIcon name="more"/></button>
                    : !isMobile && !paymentView && <button type="button" onClick={() => setShowFilters(v => !v)}
                        aria-expanded={showFilters} aria-label="More inbox filters" title="More inbox filters">
                        <MoreHorizontal size={19} aria-hidden/>More
                    </button>}
                </div>
    );
    const inboxBands = (<>
            <SunriseTabs {...tabProps} scope={phone ? undefined : scopeName}/>
            {!contactReview && <div className={sunrise.filters}>
                {!dockChannels && channelBar}
                {!paymentView && (selectMode ? (
                    <div className="flex items-center justify-between h-9 mb-2">
                        <h1 className="text-[11px] font-semibold" style={{ color: "#1c2917", letterSpacing: "-0.01em" }}>
                            {selected.size} selected
                        </h1>
                        <div className="flex items-center gap-2">
                                <button
                                    onClick={() => setSelected(
                                        selected.size === groupedConvs.length
                                            ? new Set()
                                            : new Set(groupedConvs.map(rowKeyOf)))}
                                    className="text-[10px] font-medium px-2 py-1 rounded-lg hover:bg-[#f0f4ec]"
                                    style={{ color: "#427425" }}
                                >
                                    {selected.size === groupedConvs.length && groupedConvs.length > 0
                                        ? "Clear" : "Select all"}
                                </button>
                                <button
                                    onClick={exitSelect}
                                    className="text-[10px] font-medium px-2 py-1 rounded-lg hover:bg-[#f0f4ec]"
                                    style={{ color: "#8a9e80" }}
                                >
                                    Cancel
                                </button>
                        </div>
                    </div>
                ) : !phone && (!desktopPreviewQueue || showFilters) ? (
                    <div key={queue} className={sunrise.toolbar}>
                        <OwnerFilters value={interceptFilter === "ai" ? "ai" : owner}
                            onChange={next => {
                                setOwner(next === "ai" ? "all" : next);
                                setInterceptFilter(next === "ai" ? "ai" : "all");
                            }}/>
                        {(desktopSearchTarget === undefined || isMobile) && <InboxSearch value={searchQ} change={setSearchQ}/>}
                        <button
                            onClick={() => setSelectMode(true)}
                            title="Select several (or press and hold a chat)"
                            data-tool="select"
                            aria-label="Select several chats"
                        >
                            <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
                                      d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2m-6 9l2 2 4-4" />
                            </svg>
                        </button>
                        <button
                            onClick={() => setShowFilters((f) => !f)}
                            title="More filters"
                            aria-expanded={showFilters}
                            data-tool="filter"
                            aria-label="More filters"
                        >
                            <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 6h16M7 12h10M10 18h4" />
                            </svg>
                        </button>
                    </div>
                ) : null)}
                {/* Extra filters */}
                {!paymentView && showFilters && (
                    <div className="mt-2 mb-2 flex gap-1.5 flex-wrap overflow-y-auto max-h-32">
                        {phone && <OwnerFilters value={interceptFilter === "ai" ? "ai" : owner} onChange={next => {
                            setOwner(next === "ai" ? "all" : next); setInterceptFilter(next === "ai" ? "ai" : "all");
                        }}/>}
                        {/* Tag filter */}
                        {allTags.length > 0 && (
                            <>
                                <button
                                    key="all-tags"
                                    onClick={() => setTagFilter("all")}
                                    className={`h-6 px-2.5 rounded-md text-xs font-medium transition-colors ${tagFilter === "all" ? "text-white" : "bg-[#e6f3d8] text-[#699a32]"}`}
                                    style={
                                        tagFilter === "all"
                                            ? { backgroundColor: "#589b31" }
                                            : undefined
                                    }
                                >
                                    All tags
                                </button>
                                {allTags.map((tag) => (
                                    <button
                                        key={tag}
                                        onClick={() =>
                                            setTagFilter(
                                                tag === tagFilter ? "all" : tag,
                                            )
                                        }
                                        className={`h-6 px-2.5 rounded-md text-xs font-medium transition-colors ${tagFilter === tag ? "text-white" : "bg-[#e6f3d8] text-[#699a32]"}`}
                                        style={
                                            tagFilter === tag
                                                ? { backgroundColor: "#589b31" }
                                                : undefined
                                        }
                                    >
                                        {tag}
                                    </button>
                                ))}
                                <div className="w-full" />
                            </>
                        )}
                        {(["all", "human", "paused"] as const).map(
                            (m) => (
                                <button
                                    key={m}
                                    onClick={() => { setOwner("all"); setInterceptFilter(m); }}
                                    className={`h-6 px-2.5 rounded-md text-xs font-medium capitalize transition-colors ${interceptFilter === m ? "text-white" : "bg-[#e6f3d8] text-[#699a32]"}`}
                                    style={
                                        interceptFilter === m
                                            ? { backgroundColor: "#589b31" }
                                            : undefined
                                    }
                                >
                                    {m}
                                </button>
                            ),
                        )}
                    </div>
                )}
            </div>}
    </>);
    const listWidth = fullDesk ? undefined : isMobile ? "100%" : desktopPayments || desktopPreviewQueue ? "clamp(300px, 25vw, 384px)"
        : profileDrawer ? LIST_WIDTH : "clamp(310px,24vw,410px)";
    const contactQueuePanel = contactReview && <ContactConfirmations agentId={currentAgentId} open={id => {
        choose("all");
        void handleSelectConv(id, false);
    }}/>;
    const ConvList = (
        <div
            className={`flex flex-col h-full min-h-0 bg-white ${sunrise.inbox}`}
            data-desk={fullDesk}
            data-review-workspace={desktopPayments || desktopPreviewQueue || undefined}
            data-conversation-queue={desktopPreviewQueue || undefined}
            data-desktop-inbox={!profileDrawer || undefined}
            style={{
                flex: fullDesk ? "1 1 0" : undefined,
                width: listWidth,
                minWidth: fullDesk ? 0 : listWidth,
                borderRight: phone ? undefined : "1px solid #edf0ea",
            }}
        >
            {phoneSearch ? <div className={sunrise.phoneSearch} role="search" aria-label="Search conversations">
                <header><h1>Search conversations</h1><button type="button" onClick={closePhoneSearch}>Close</button></header>
                <div className={sunrise.phoneSearchFields}>
                    <div className={sunrise.searchScope}>Searching in <span>{scopeName}</span>
                        {scopeName !== "All channels" && <button type="button" onClick={() => setSearchAllChannels(true)}>Search all channels</button>}
                    </div>
                    <label className={sunrise.phoneSearchInput}>
                        <PhoneInboxIcon name="search"/>
                        <input type="search" aria-label="Search by name" placeholder="Search by name" value={searchQ}
                            autoFocus autoComplete="off" onChange={e => setSearchQ(e.target.value)}
                            onKeyDown={e => { if (e.key === "Escape") {e.preventDefault(); closePhoneSearch();} }}/>
                        {searchQ && <button type="button" aria-label="Clear search" onClick={() => setSearchQ("")}>×</button>}
                    </label>
                </div>
            </div> : inboxBands}

            <InboxHealth inbox={inbox}/>
            {contactReview ? (isMobile ? contactQueuePanel : null) : paymentView ? <PaymentList canManage={canManageOrders} key={queue} payments={payments} paid={queue === "paid"}
                search={paymentSearch} changeSearch={setPaymentSearch} channel={channelTab} open={openPayment}
                inspect={profileDrawer ? undefined : row => void openPayment(row.conversation_id, false, row)}
                compact={!profileDrawer && !fullDesk} selected={paymentSelection} desktopPayments={desktopPayments}/> : <>
            {work !== "all" && <div className={sunrise.caption}>{summary?.[work] == null ? "Waiting for inbox data…" :
                "Unread requests for help and due follow-ups"}</div>}
            {/* Conversation list — paged: the next page of people loads as the
                list nears its end. */}
            <div
                ref={listRef}
                onScroll={onListScroll}
                className={`flex-1 overflow-y-auto scrollbar-none ${sunrise.chatList}`}
                style={{ backgroundColor: "#ffffff" }}
            >
                {phoneSearch && !searchQ.trim() && <div className={sunrise.phoneSearchEmpty}>
                    <h2>Find a conversation</h2><p>Search by name in {scopeName.toLowerCase()}.</p>
                </div>}
                {phone && !phoneSearch && <div className={sunrise.inboxTitle}>
                    <h1>{work === "attention" ? "Action queue" : "Inbox"}</h1>
                    <span>{scopeName}</span>
                </div>}
                {(!phoneSearch || searchQ.trim()) && filteredConvs.length === 0 && !inbox?.pageError && !inbox?.offline && (
                    <div className="py-16 text-center">
                        <p className="text-[10px]" style={{ color: "#b5c9a8" }}>
                            {/* A filter's first page is on its way — "none found"
                                would be a claim the server has not made yet. */}
                            {inbox && inbox.listState === "cold"
                                ? "Loading…"
                                : searchQ.trim()
                                    ? `No chats match “${searchQ.trim()}”`
                                    : "No conversations found"}
                        </p>
                        {/* an empty list under a search says WHY, and how to undo it */}
                        {searchQ.trim() && !(inbox && inbox.listState === "cold") && (
                            <button
                                type="button"
                                onClick={() => setSearchQ("")}
                                className="mt-3 text-[10px] font-medium px-3 py-1.5 rounded-lg"
                                style={{ color: "#2f6b14", backgroundColor: "#eef5e8" }}
                            >
                                Clear search
                            </button>
                        )}
                    </div>
                )}
                {(phoneSearch && !searchQ.trim() ? [] : groupedConvs).map((group, rowIndex) => {
                    // The row shows the person; the ACTIVE conversation is whichever
                    // sibling (channel) is open — default to the representative.
                    const activeSib =
                        group.siblings.find((s) => s.id === activeConvId) ?? group.rep;
                    const conv = activeSib;
                    const isActive = group.siblings.some((s) => s.id === activeConvId);
                    const hasUnread = group.unread > 0;
                    const multi = group.siblings.length > 1;
                    const rowName = displayName(conv.name, conv.wa_id);
                    // Human pickup on ANY of this person's channels shows on the
                    // row — not only when the human-handled sibling is the open one.
                    const humanSib = group.siblings.find((s) => s.intercept_mode === "human");
                    const chipConv = conv.intercept_mode === "human" ? conv : humanSib ?? conv;
                    // What they last said about buying (Stage 3) — only the states
                    // that change what the team should do next are shown.
                    const paymentClaim = canSeePayments && group.siblings.some(s => claims.has(s.id));
                    const followUpDue = group.siblings.some(s => s.follow_up_due);
                    const rowState = group.siblings.map(s => s.customer_state)
                        .find((v) => v && CUSTOMER_STATE_WORD[v]) ?? null;
                    // Completed (paid) orders for the person behind this row —
                    // siblings of one person carry the same count, so max is it.
                    const rowOrders = Math.max(
                        0,
                        ...group.siblings.map((s) => (s as any).orders_count || 0),
                    );
                    const rowKey = group.rep.person_id ?? group.rep.id;
                    const isPicked = selected.has(rowKey);
                    const heldHere = group.siblings.some((s) => s.intercept_mode === "human");
                    // Press and hold to start selecting — the WhatsApp gesture,
                    // so nobody has to find the toolbar button first.
                    const startPress = () => {
                        longPressed.current = false;   // every press starts clean
                        if (selectMode) return;
                        if (pressTimer.current) clearTimeout(pressTimer.current);
                        pressTimer.current = setTimeout(() => {
                            longPressed.current = true;
                            setSelectMode(true);
                            setSelected(new Set([rowKey]));
                            anchorRow.current = rowIndex;
                        }, 450);
                    };
                    const cancelPress = () => {
                        if (pressTimer.current) {
                            clearTimeout(pressTimer.current);
                            pressTimer.current = null;
                        }
                    };
                    const history = queue === "returning" && canSeePayments && rowOrders > 0;
                    const action = queue === "attention";
                    const canAssign = canAssignConversation(conv);
                    return (
                        <div key={rowKey} data-action-queue-row={action || undefined}>
                        <button
                            onClick={(e) => {
                                if (longPressed.current) { longPressed.current = false; return; }
                                if (selectMode) toggleRow(rowKey, rowIndex, e.shiftKey);
                                else {
                                    setInboxReview(undefined);
                                    setFullChatId(undefined);
                                    handleSelectConv(conv.id, !desktopPreviewQueue);
                                }
                            }}
                            onPointerDown={startPress}
                            onPointerUp={cancelPress}
                            onPointerLeave={cancelPress}
                            onPointerCancel={cancelPress}
                            onContextMenu={(e) => {
                                // Right-click is the desktop equivalent of the hold.
                                if (selectMode) return;
                                e.preventDefault();
                                setSelectMode(true);
                                setSelected(new Set([rowKey]));
                                anchorRow.current = rowIndex;
                            }}
                            className={`w-full text-left p-4 transition-colors relative ${sunrise.row}`} data-current={isActive || isPicked}
                            aria-current={isActive ? "true" : undefined}
                            style={{
                                backgroundColor: isPicked ? "#eef6e5" : isActive ? "#fdf6e9" : "transparent",
                                borderLeft: `3px solid ${isPicked ? "#589b31" : isActive ? ROW_ACCENT : "transparent"}`,
                                // Off-screen rows skip layout + paint entirely —
                                // scrolling only ever renders the visible slice.
                                contentVisibility: "auto",
                                containIntrinsicSize: "auto 74px",
                                userSelect: selectMode ? "none" : undefined,
                            } as React.CSSProperties}
                            onMouseEnter={(e) => {
                                if (!isActive && !isPicked) (e.currentTarget as HTMLElement).style.backgroundColor = "#fbfaf6";
                            }}
                            onMouseLeave={(e) => {
                                if (!isActive && !isPicked) (e.currentTarget as HTMLElement).style.backgroundColor = "transparent";
                            }}
                        >
                            <div className="flex items-start gap-3">
                                {selectMode && (
                                    <span
                                        title={heldHere ? undefined : "Already with Neema — nothing to release"}
                                        className="flex-shrink-0 mt-3 w-[18px] h-[18px] rounded-md border flex items-center justify-center transition-all"
                                        style={{
                                            borderColor: isPicked ? "#589b31" : "#cfdac6",
                                            backgroundColor: isPicked ? "#589b31" : "#fff",
                                            transform: isPicked ? "scale(1)" : "scale(0.92)",
                                            // A row Neema already handles stays selectable but
                                            // reads as a no-op, so the count never surprises.
                                            opacity: heldHere ? 1 : 0.45,
                                        }}
                                    >
                                        {isPicked && (
                                            <svg className="w-3 h-3 text-white" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={3} d="M5 13l4 4L19 7" />
                                            </svg>
                                        )}
                                    </span>
                                )}
                                <div className="relative flex-shrink-0">
                                    <Avatar
                                        name={rowName}
                                        customerKey={conv.person_id || conv.id}
                                        src={conv.avatar_url}
                                        size={phone ? 41 : 40}
                                    />
                                    <span className={sunrise.overlay}><ChannelIcon channel={conv.channel}/></span>
                                </div>
                                <div className="flex-1 min-w-0">
                                    <div className={`flex items-center justify-between mb-0.5 ${sunrise.rowSummary}`}>
                                        <div className={sunrise.listIdentity}>
                                        <span
                                            className={sunrise.name}
                                            style={{
                                                fontWeight: hasUnread ? 750 : 600,
                                                color: "#1c2917",
                                            }}
                                        >
                                            {rowName}
                                        </span>
                                        <CustomerFacts conversation={identities.get(conv.id) ?? conv} handler={chipConv} agent={currentAgentId}/>
                                        </div>
                                        <span className={`flex items-center gap-1.5 flex-shrink-0 ml-2 ${sunrise.rowMetrics}`}>
                                            {hasUnread && (
                                                <span aria-label={group.unread+" unread messages"} className="min-w-[18px] h-[18px] px-1 text-white text-[10px] font-bold rounded-full flex items-center justify-center" style={{ backgroundColor: "#007b60" }}>
                                                    {group.unread > 99
                                                        ? "99+"
                                                        : group.unread}
                                                </span>
                                            )}
                                            {/* Repeat-buyer badge: how many orders this
                                                customer has completed (paid) before. */}
                                            {rowOrders > 0 && (
                                                <span
                                                    title={`${rowOrders} completed order${rowOrders > 1 ? "s" : ""}`}
                                                    className="min-w-[16px] h-[16px] px-1 rounded-full text-white text-[10px] font-bold inline-flex items-center justify-center leading-none"
                                                    style={{
                                                        background: "linear-gradient(135deg, #f59e0b, #d97706)",
                                                        boxShadow: "0 1px 2px rgba(217,119,6,.35)",
                                                    }}
                                                >
                                                    {rowOrders > 99 ? "99+" : rowOrders}
                                                </span>
                                            )}
                                            <span
                                                className={sunrise.time} data-unread={hasUnread}
                                            >
                                                {group.lastAt
                                                    ? timeAgo(group.lastAt)
                                                    : ""}
                                            </span>
                                        </span>
                                    </div>
                                    {/* Keep the full preview width below the customer details. */}
                                    <div className="flex flex-col gap-0.5">
                                        <div className="flex items-center gap-1 flex-wrap">
                                            {/* Channel chips — one per linked channel for
                                                this person. Click loads THAT channel's
                                                thread. The open one is filled; the rest are
                                                tinted. A lone channel is just a pill. */}
                                            {multi && group.siblings.map((sib) => {
                                                const scfg = CHANNEL_CONFIG[sib.channel as Channel];
                                                if (!scfg) return null;
                                                const open = sib.id === activeConvId;
                                                const chipUnread = (sib.unread || 0) > 0;
                                                return (
                                                    <span
                                                        key={sib.id}
                                                        role={multi ? "button" : undefined}
                                                        onClick={
                                                            multi
                                                                ? (e) => {
                                                                      e.stopPropagation();
                                                                      handleSelectConv(sib.id);
                                                                  }
                                                                : undefined
                                                        }
                                                        title={multi ? `Open ${sib.channel}` : undefined}
                                                        className="text-[10px] font-bold px-1.5 h-[16px] rounded border flex items-center leading-none relative"
                                                        style={{
                                                            // Matches the channel-tab palette:
                                                            // filled brand colour when open, a soft
                                                            // tint of the same hue otherwise.
                                                            backgroundColor: open ? scfg.color : scfg.color + "14",
                                                            borderColor: open ? scfg.color : scfg.color + "33",
                                                            color: open ? "#fff" : scfg.color,
                                                            cursor: multi ? "pointer" : "default",
                                                        }}
                                                    >
                                                        {CH_SHORT[sib.channel as Channel]}
                                                        {multi && chipUnread && !open && (
                                                            <span
                                                                className="absolute -top-1 -right-1 w-1.5 h-1.5 rounded-full"
                                                                style={{ backgroundColor: "#589b31" }}
                                                            />
                                                        )}
                                                    </span>
                                                );
                                            })}
                                            {followUpDue && <span className={sunrise.due}>Follow-up due</span>}
                                            {paymentClaim && <span className={sunrise.claim}>Payment reported</span>}
                                            {rowState && (!paymentClaim || rowState !== "paid_claim") && (
                                                <span
                                                    className="text-[10px] font-semibold px-1.5 h-[16px] rounded border flex items-center leading-none"
                                                    title={`They said: ${CUSTOMER_STATE_WORD[rowState]}`}
                                                    style={{ backgroundColor: "#fff7ed", borderColor: "#fdba74", color: "#9a3412" }}
                                                >
                                                    {CUSTOMER_STATE_WORD[rowState]}
                                                </span>
                                            )}

                                        </div>
                                        {desktopRepeatQueue && rowOrders > 0 && <p className={sunrise.repeatRowCount}>
                                            {rowOrders} completed {rowOrders === 1 ? "purchase" : "purchases"}
                                        </p>}
                                        <p
                                            className={`line-clamp-2 break-words ${sunrise.preview}`} data-unread={hasUnread}
                                            style={{
                                                color: hasUnread ? "var(--ink)" : "var(--muted-ink)",
                                                fontWeight: hasUnread ? 500 : 400,
                                            }}
                                        >
                                            {conv.last_message ??
                                                "No messages yet"}
                                        </p>
                                    </div>
                                </div>
                            </div>
                        </button>
                        {!phoneSearch && !selectMode && (history && !desktopRepeatQueue || action && !desktopActionQueue) && <div className={sunrise.queueRowActions}>
                            {history && <button type="button" onClick={() => {
                                if (profileDrawer) setInboxReview({id: conv.id, kind: "history"});
                                else {
                                    setInboxReview(undefined);
                                    handleSelectConv(conv.id, false);
                                    setWorkspaceTab("insights");
                                }
                            }}>
                                {rowOrders} completed {rowOrders === 1 ? "purchase" : "purchases"}
                            </button>}
                            {action && <>
                                {canHandleConversations && (conv.intercept_mode === "ai" || (conv.intercept_mode === "human" && conv.assigned_agent_id !== currentAgentId)) &&
                                    <button type="button" data-queue-primary onClick={() => {
                                        setHandoffFailed(false);
                                        setInboxReview({id: conv.id, kind: "handoff"});
                                    }}>Review handoff</button>}
                                {canAssign && <button type="button" onClick={() => setTransferModal(conv.id)}>Assign to teammate</button>}
                                <button type="button" onClick={() => setInboxReview({id: conv.id, kind: "activity"})}>Activity history</button>
                                {canHandleConversations && <button type="button" onClick={() => {
                                    if (!profileDrawer) handleSelectConv(conv.id, false);
                                    setInboxReview({id: conv.id, kind: "delivery"});
                                }}>Review delivery request</button>}
                            </>}
                        </div>}
                        </div>
                    );
                })}
                {(!phoneSearch || searchQ.trim()) && inbox && filteredConvs.length > 0 && (inbox.loadingMore || inbox.hasMore) && (
                    <div className="py-4 text-center">
                        {inbox.loadingMore ? (
                            <p className="text-xs" style={{ color: "#b5c9a8" }}>Loading more…</p>
                        ) : (
                            // Scrolling loads the next page on its own; the button is
                            // for a keyboard, a screen reader, or a list too short to scroll.
                            <button
                                type="button"
                                onClick={() => inbox.loadMore()}
                                className="text-xs font-medium hover:underline"
                                style={{ color: "#589b31" }}
                            >
                                {inbox.moreError ? "Couldn’t load more · Retry" : "Load more conversations"}
                            </button>
                        )}
                    </div>
                )}
            </div>

            {/* Bulk action bar — only while selecting, so it never costs space */}
            {selectMode && (
                <div
                    className="px-3 py-2.5 flex items-center gap-2"
                    style={{ borderTop: "1px solid #edf0ea", backgroundColor: "#fbfcfa" }}
                >
                    <div className="flex-1 min-w-0">
                        <p className="text-[10px] font-medium truncate" style={{ color: "#3d5a30" }}>
                            {selected.size === 0
                                ? "Tap chats to select"
                                : `${selected.size} chat${selected.size === 1 ? "" : "s"} selected`}
                        </p>
                        {selected.size > 0 && (
                            <p className="text-[10px]" style={{ color: "#8a9e80" }}>
                                {selectedHeldIds.length === 0
                                    ? "none are human-held"
                                    : `${selectedHeldIds.length} to hand back to Neema`}
                            </p>
                        )}
                    </div>
                    {phone && <button type="button" className={sunrise.markSelectionRead}
                        onClick={() => void markSelectionRead()} disabled={bulkBusy || selectedUnread.length === 0}>Mark as read</button>}
                    <button
                        onClick={releaseSelected}
                        disabled={bulkBusy || selectedHeldIds.length === 0}
                        className="text-xs font-semibold px-3 h-8 rounded-lg text-white transition-opacity disabled:opacity-40"
                        style={{ backgroundColor: "#589b31" }}
                    >
                        {bulkBusy ? "Releasing…" : `Release${selectedHeldIds.length ? ` ${selectedHeldIds.length}` : ""}`}
                    </button>
                </div>
            )}
            </>}
            {dockChannels && !contactReview && !phoneSearch && (!phone || !selectMode) && (phone || !paymentView) && <div className={sunrise.channelDock} data-phone-dock={phone}>{channelBar}</div>}
            {phone && moreInboxOpen && !phoneSearch && !selectMode &&
                <div className={sunrise.phoneMoreLayer} onKeyDown={e => { if (e.key === "Escape") setMoreInboxOpen(false); }}>
                    <button type="button" className={sunrise.phoneMoreScrim} aria-label="Dismiss more options" onClick={() => setMoreInboxOpen(false)}/>
                    <div role="group" aria-label="More inbox options" className={sunrise.phoneMorePanel}>
                        {!paymentView && <button type="button" onClick={() => {setMoreInboxOpen(false); setSelectMode(true);}}>
                            <PhoneInboxIcon name="clip"/>Select
                        </button>}
                        <button type="button" onClick={() => {setMoreInboxOpen(false); if (paymentView) choose("all"); setShowFilters(v => paymentView || !v);}}>
                            <PhoneInboxIcon name="filter"/>Filter
                        </button>
                    </div>
                </div>}
        </div>
    );

    const openActivityChat = async (id: string, at: string | null, messageId?: string | null) => {
        const request = ++opening.current;
        if (id !== activeConvId && !conversations.some(c => c.id === id)) {
            try {
                const row = mapConversation(await conversationsApi.get(id));
                if (request !== opening.current) return;
                if (inbox) inbox.reveal([row]);
                else setConversations(rows => rows.some(c => c.id === id) ? rows : [row, ...rows]);
            } catch {
                if (request === opening.current) onToast("Couldn’t open this chat. Try again.");
                return;
            }
        }
        setMobileCrmOpen(false);
        closeActivity();
        if (id !== activeConvId) handleSelectConv(id);
        else setPaymentSelection(undefined);
        if (desktopPreviewQueue) setFullChatId(id);
        if (at || messageId) setActivitySource({id, at, messageId});
    };
    const latestActivity = ledger?.events.find(event => event.kind !== "flag" && event.level !== "technical");
    const activePayment = paymentView && canSeePayments && !payments.error && paymentSelection && activeConv && paymentSelection.id === activeConv.id &&
        [...payments.pending, ...payments.paid, ...payments.closed].find(row =>
            (!desktopPayments || paymentMatches(row, channelTab, paymentSearch)) && matchesPaymentSelection(row, paymentSelection));
    const paymentPreview = desktopPayments && activePayment ? activePayment : undefined;
    const reviewPayments = paymentPreview && activeConv
        ? [...evidence, ...threadEvidence({pending: payments.closed, paid: []}, activeConv.id, activeConv.person_id)]
        : [];
    const verifiedPaid = !!paymentPreview?.order && !paymentPreview.review_state;
    const shownReport = paymentPreview && paymentSelection && selectedPaymentReport(paymentPreview, paymentSelection);
    const visibleInQueue = activeConv && groupedConvs.some(group =>
        group.siblings.some(conversation => conversation.id === activeConv.id));
    const desktopRepeat = desktopRepeatQueue && visibleInQueue && activeConv;
    const repeatPreview = desktopRepeat && fullChatId !== activeConv.id;
    const repeatHistory = usePurchaseHistory(desktopRepeat ? activeConv.id : undefined, currentAgentId);
    const repeatCount = purchaseCount(repeatHistory.data);
    const desktopAction = !profileDrawer && work === "attention" && visibleInQueue && activeConv;
    const currentHandoffOwner = desktopAction && activeConv.assigned_agent_id
        ? activeConv.assigned_agent_id === currentAgentId ? "Assigned to you"
            : activeConv.assigned_agent_name || agents.find(agent => agent.id === activeConv.assigned_agent_id)?.name || "Assigned to a teammate"
        : "Unassigned";
    const actionPreview = desktopAction && fullChatId !== activeConv.id;
    const desktopDelivery = canHandleConversations && actionPreview &&
        inboxReview?.kind === "delivery" && inboxReview.id === activeConv.id;
    const reviewPreview = !!paymentPreview || !!actionPreview || !!repeatPreview;
    const queueChatActions = !!actionPreview || (!!paymentPreview && !verifiedPaid);
    const showPauseShortcut = queueChatActions || (!reviewPreview && (work === "attention" || queue === "pending"));
    const handlingMode = activeConv?.intercept_mode;
    const claimLabel = canHandleConversations && handlingMode === "ai" ? "Intercept"
        : actionPreview && canHandleConversations && handlingMode === "paused" ? "Intercept"
        : queueChatActions && handlingMode === "human" && !activeConv?.assigned_agent_id && canHandleConversations ? "Pick up"
        : queueChatActions && convOwnedByOther && canOverride ? "Take over"
        : null;
    const reviewHandoff = (id: string) => {
        setHandoffFailed(false);
        setInboxReview({id, kind: "handoff"});
    };
    const hasOlderCalls = useConversationHasCalls(!reviewPreview && !threadCalls.length ? activeConv?.id : undefined);
    const showCallHistoryEntry = threadCalls.length > 0 || hasOlderCalls;
    const openDeliveryDraft = (id: string, text: string) => {
        setDeliveryDraft({id, text});
        if (activeConvId !== id || isMobile) handleSelectConv(id, false);
        setInboxReview(undefined);
    };
    const reviewConversation = conversations.find(c => c.id === inboxReview?.id);
    const reviewSubtitle = reviewConversation ? [displayName(reviewConversation.name, reviewConversation.wa_id),
        CHANNEL_CONFIG[reviewConversation.channel as Channel]?.label].filter(Boolean).join(" · ") : "";
    const reviewHeld = reviewConversation?.intercept_mode === "human" && !!reviewConversation.assigned_agent_id;
    const reviewCanClaim = canHandleConversations && (!reviewHeld || isSuperuser);
    const closeInboxReview = () => setInboxReview(undefined);
    const inlineHandoff = !!actionPreview && inboxReview?.kind === "handoff" && inboxReview.id === activeConv.id;
    const handoffContent = reviewConversation && <>
        <div className={sunrise.reviewFacts}>
            <strong>Latest customer message</strong>
            <p>{reviewConversation.last_message || "No messages yet"}</p>
        </div>
        <p>{reviewCanClaim ? "This moves the conversation to Me. You’ll handle it and automated replies will pause."
            : "Ask the assigned teammate to hand over this conversation."}</p>
        {handoffFailed && <p role="alert">Couldn’t complete the handoff. Refresh the conversation or try again.</p>}
        <div className={sunrise.paymentSheetActions} data-footer>
            <button type="button" disabled={!!convBusy} onClick={closeInboxReview}>Cancel</button>
            <button type="button" data-primary disabled={!!convBusy || (reviewHeld && reviewConversation.assigned_agent_id === currentAgentId)}
                onClick={async () => {
                    setHandoffFailed(false);
                    const ok = reviewCanClaim ? await intercept(reviewConversation.id) : await askHandover(reviewConversation.id);
                    if (!ok) { setHandoffFailed(true); return; }
                    closeInboxReview();
                    if (reviewCanClaim) {
                        choose("yours");
                        setChannelTab(channelTab);
                        if (!isMobile) handleSelectConv(reviewConversation.id, false);
                    }
                }}>{convBusy ? "Working…" : reviewCanClaim ? "Take over" : "Ask for handoff"}</button>
        </div>
    </>;
    const InboxReviewEl = inboxReview && reviewConversation && (
        inboxReview.kind === "history" ? canSeePayments && <PurchaseHistorySheet key={reviewConversation.id}
            id={reviewConversation.id} agentId={currentAgentId} subtitle={reviewSubtitle} close={closeInboxReview}/>
        : inboxReview.kind === "activity" ? <QueueActivitySheet key={reviewConversation.id} id={reviewConversation.id}
            subtitle={reviewSubtitle} agentId={currentAgentId} canSeeOrders={canSeePayments} close={closeInboxReview}
            openFull={() => { closeInboxReview(); handleSelectConv(reviewConversation.id, false); showActivity(); }}/>
        : inboxReview.kind === "delivery" ? profileDrawer && canHandleConversations &&
            <InboxReviewSheet title="Resolve delivery exception" subtitle={reviewSubtitle} close={closeInboxReview}>
                <DeliveryDecision key={reviewConversation.id} message={reviewConversation.last_message}
                    cancel={closeInboxReview} onDraft={text => openDeliveryDraft(reviewConversation.id, text)}/>
            </InboxReviewSheet>
        : !inlineHandoff && canHandleConversations && <InboxReviewSheet
            title={reviewCanClaim ? "Take over conversation?" : "Request handoff"} subtitle={reviewSubtitle}
            close={() => { if (!convBusy) closeInboxReview(); }}>
            {handoffContent}
        </InboxReviewSheet>);
    const transferConversation = conversations.find(c => c.id === transferModal);
    const inlineAssignment = !!actionPreview && activeConv.id === transferConversation?.id;
    const assignmentCard = transferConversation && <AssignTeammateSheet key={transferConversation.id}
        inline={inlineAssignment}
        subtitle={[displayName(transferConversation.name, transferConversation.wa_id),
            CHANNEL_CONFIG[transferConversation.channel as Channel]?.label].filter(Boolean).join(" · ")}
        agents={agents.filter(agent => agent.is_available && agent.id !== transferConversation.assigned_agent_id)}
        canAssign={canAssignConversation(transferConversation)} busy={!!convBusy}
        assign={agent => transfer(transferConversation.id, agent.id)} close={() => setTransferModal(undefined)}/>;
    const TransferModalEl = !inlineAssignment && assignmentCard;

    const activityWorkspace = {
        tab: workspaceTab,
        select: setWorkspaceTab,
        hold: workspaceHold,
        quote: workspaceQuote,
        openQuote: workspaceQuote && activeConv ? () => openActivityChat(activeConv.id, workspaceQuote.at, workspaceQuote.message_id) : undefined,
        latest: latestActivity && {label: latestActivity.label, at: latestActivity.at},
        shortcut: desktopAction ? {label: "Activity history", tab: "activity" as const} : undefined,
        openPurchases: repeatPreview ? () => document.getElementById("inbox-purchase-history")?.focus() : undefined,
        contextIdentity: !profileDrawer && (activePayment || desktopRepeat || actionPreview) && activeConv && <div className={sunrise.workspaceContact}>
            {reviewPreview ? <span className={sunrise.pendingChannel}><ChannelIcon channel={activeConv.channel}/></span>
                : <Avatar name={displayName(activeConv.name, activeConv.wa_id)} src={activeConv.avatar_url}
                    customerKey={activeConv.person_id || activeConv.id} size={38}/>}
            <div className="min-w-0">
                <h3 className="truncate">{displayName(activeConv.name, activeConv.wa_id)}</h3>
                <small>{CHANNEL_CONFIG[activeConv.channel as Channel]?.label}</small>
                {paymentPreview && <span data-payment-tag data-paid={verifiedPaid || undefined}>
                    {verifiedPaid ? "Paid" : "Pending"}
                </span>}
                {actionPreview && <span data-payment-tag>{activeConv.follow_up_due ? "Follow-up due" : "Needs attention"}</span>}
                {repeatPreview && <span data-payment-tag>Repeat</span>}
            </div>
        </div>,
        compactProfile: !!actionPreview || !!repeatPreview,
        activity: <div className={sunrise.workspaceActivity}>
            <CustomerJourney key={activityScope}
                onOpenChat={openActivityChat} ordersAllowed={!!ledger?.orders}
                events={ledger?.events ?? []} evidence={[]}
                paymentError={false} partial={false} failed={!!ledger?.failed} loading={!ledger}
                retry={() => retryActivity(n => n + 1)} close={closeActivity}/>
        </div>,
    };
    const showActivity = () => {
        setWorkspaceTab("activity");
        showProfile();
    };

    const ThreadPanel = (
        <div className={fullDesk ? "hidden" : "flex flex-1 min-w-0 overflow-hidden relative"}>
            <div className={`flex flex-col flex-1 min-w-0 overflow-hidden relative bg-[#f8fafc] dark:bg-[#101b30] ${sunrise.focus}`} data-inbox-thread data-review-thread={reviewPreview || undefined}>
                {noChat ? (
                    <NoChatPane key={noChat.waId} waId={noChat.waId} name={noChat.name} prefill={noChat.prefill}
                        onToast={onToast}
                        onBack={() => { setNoChat(null); if (isMobile) setMobilePanel("list"); }} />
                ) : !activeConv ? (
                    <div className="flex-1 flex items-center justify-center" style={{ color: "#c5d5bc" }}>
                        <div className="text-center">
                            <div className="text-4xl mb-2">💬</div>
                            <p className="text-[10px]">Select a conversation</p>
                        </div>
                    </div>
                ) : (
                    <>
                        {!callHistoryOpen && canHandleConversations && deliveryDraft?.id === activeConv.id &&
                            <div className={sunrise.deliveryDraft}>
                                <strong>Delivery reply draft</strong>
                                <p>{deliveryDraft.text}</p>
                                {!canCompose && <p>Take over the conversation to use this draft.</p>}
                                {canCompose && window24?.mode === "closed" && <p>The messaging window is closed. The draft is still available here.</p>}
                                <div className={sunrise.reviewButtons}>
                                    <button type="button" onClick={() => setDeliveryDraft(undefined)}>Dismiss</button>
                                    <button type="button" disabled={!canCompose || window24?.mode === "closed"} onClick={() => {
                                        putInComposer(deliveryDraft.text); setDeliveryDraft(undefined);
                                    }}>Use as reply</button>
                                </div>
                            </div>}
                        {callHistoryOpen && <ConversationCallHistory key={activeConv.id} conversation={activeConv}
                            initialCall={callHistory?.call ?? null} onClose={closeCallHistory} composerReady={canCompose}
                            onUseReply={text => { setCallHistory(null); putInComposer(text); }}/>}
                        <div className={callHistoryOpen ? "hidden" : "flex min-h-0 flex-1 flex-col"}>
                        {/* Thread header */}
                        <div className={sunrise.threadHead} data-phone={phone} data-queue-actions={queueChatActions || undefined}>
                            {(isMobile || (paymentView && !desktopPayments)) && (
                                <button
                                    onClick={() => {opening.current++; closeActivity(); setInspecting(false); setMobilePanel("list");}}
                                    aria-label={paymentView ? "Back to payment desk" : "Back to inbox"} className={sunrise.back}
                                >
                                    <svg
                                        className="w-5 h-5"
                                        fill="none"
                                        stroke="currentColor"
                                        viewBox="0 0 24 24"
                                    >
                                        <path
                                            strokeLinecap="round"
                                            strokeLinejoin="round"
                                            strokeWidth={2}
                                            d="M15 19l-7-7 7-7"
                                        />
                                    </svg>
                                </button>
                            )}
                            {reviewPreview ? <div className={sunrise.pendingThreadIdentity}>
                                <span className={sunrise.pendingChannel}><ChannelIcon channel={activeConv.channel}/></span>
                                <div><strong>{displayName(activeConv.name, activeConv.wa_id)}</strong>
                                    <p>{[CHANNEL_CONFIG[activeConv.channel as Channel]?.label,
                                        activeConv.intercept_mode === "ai" ? "Handled by Neema"
                                            : activeConv.intercept_mode === "paused" ? "Automated replies paused"
                                            : activeConv.assigned_agent_id === currentAgentId ? "Assigned to you"
                                            : activeConv.assigned_agent_name ? `Handled by ${activeConv.assigned_agent_name}` : "Human handoff"
                                    ].filter(Boolean).join(" · ")}</p>
                                </div>
                            </div> : <ThreadIdentity conversation={identities.get(activeConv.id) ?? activeConv} agent={currentAgentId}
                                locked={convOwnedByOther && !canOverride} compact={phone}
                                onProfile={profileDrawer ? showProfile : undefined}/>}
                            <div className={sunrise.headerControls}>
                                {(!reviewPreview || queueChatActions) && <div className={sunrise.headerShortcuts}
                                    data-has-history={phone && showCallHistoryEntry}
                                    data-pause-shortcut={showPauseShortcut || undefined}
                                    role="group" aria-label="Chat actions">
                                    <ConversationCallButton key={activeConv.id} conversation={activeConv} compact={phone}
                                        showUnavailable={showPauseShortcut} onError={message => onToast(message, "error")}/>
                                    {phone && showCallHistoryEntry &&
                                        <ConversationCallHistoryEntry calls={threadCalls} compact onOpen={() => openCallHistory(null)}/>}
                                    {canHandleConversations && (
                                        <Btn small className={sunrise.headerNote} onClick={() => setNoteEditSignal(n => n + 1)} variant="secondary">
                                            <StickyNote size={14} aria-hidden/> Note
                                        </Btn>
                                    )}
                                    {claimLabel && (
                                        <Btn small className={sunrise.headerIntercept} disabled={!!convBusy}
                                            onClick={() => actionPreview ? reviewHandoff(activeConv.id) : intercept(activeConv.id)} variant="primary">
                                            {convBusy === "intercept" ? <span className="inline-block w-3 h-3 border-2 border-current border-t-transparent rounded-full animate-spin" /> : <Hand size={14} aria-hidden/>} {claimLabel}
                                        </Btn>
                                    )}
                                    {activeConv.intercept_mode === "human" && !claimLabel && (isOwner || adminHere) && (
                                        <Btn small className={sunrise.headerRelease} disabled={!!convBusy}
                                            onClick={() => release(activeConv.id)} variant="secondary">
                                            {convBusy === "release" ? <span className="inline-block w-3 h-3 border-2 border-current border-t-transparent rounded-full animate-spin" /> : <CornerUpLeft size={14} aria-hidden/>} Release
                                        </Btn>
                                    )}
                                    {showPauseShortcut && canActOnThisConv && (
                                        <button type="button" className={sunrise.headerPause} disabled={!!convBusy}
                                            title={handlingMode === "paused" ? "Resume automated replies" : "Pause automated replies"}
                                            onClick={() => handlingMode === "paused" ? release(activeConv.id) : pauseConv(activeConv.id)}>
                                            {handlingMode === "paused" ? <><Play size={14} aria-hidden/> Resume</> : <><Pause size={14} aria-hidden/> Pause</>}
                                        </button>
                                    )}
                                </div>}
                                <div className={sunrise.headerMore}>
                                    <button onClick={() => setHeadMenu(v => !v)} aria-label="More actions"
                                        aria-expanded={headMenu} className={sunrise.more}>
                                        <svg className="w-4 h-4" fill="currentColor" viewBox="0 0 24 24">
                                            <circle cx="5" cy="12" r="1.8" /><circle cx="12" cy="12" r="1.8" /><circle cx="19" cy="12" r="1.8" />
                                        </svg>
                                    </button>
                                    {headMenu && <>
                                        <div className="fixed inset-0 z-30" onClick={() => setHeadMenu(false)} />
                                            <div className={sunrise.threadMenu} aria-label="Conversation actions">
                                                {reviewPreview && canCompose && <button type="button" onClick={() => {
                                                    setHeadMenu(false);
                                                    void openActivityChat(activeConv.id, null);
                                                }}><MessageCircle size={15} aria-hidden/> Open chat</button>}
                                                {activeConv.channel !== "whatsapp" && (
                                                    <button
                                                            onClick={async () => {
                                                                setHeadMenu(false);
                                                                // Opened before the request so a popup blocker lets it through.
                                                                const tab = window.open("", "_blank");
                                                                if (tab) tab.opener = null;
                                                                try {
                                                                    const { url } = await conversationsApi.directLink(activeConv.id);
                                                                    if (url && tab) tab.location.href = url;
                                                                    else { tab?.close(); window.alert("There is no direct link for this conversation."); }
                                                                } catch {
                                                                    tab?.close();
                                                                    window.alert("Could not open it on the platform. Please try again.");
                                                                }
                                                            }}>
                                                        <ArrowUpRight size={15} aria-hidden/>
                                                        {activeConv.channel === "facebook" ? "Open the comment on Facebook"
                                                            : activeConv.channel === "instagram" ? "Open on Instagram"
                                                            : "Open in the Page inbox"}
                                                    </button>
                                                )}
                                                {profileDrawer && <button onClick={() => {
                                                    setHeadMenu(false); showProfile();
                                                }}><UserRound size={15} aria-hidden/> Profile</button>}
                                                {!showPauseShortcut && canActOnThisConv && activeConv.intercept_mode !== "paused" && <button disabled={!!convBusy} onClick={() => {
                                                    setHeadMenu(false); pauseConv(activeConv.id);
                                                }}><Pause size={15} aria-hidden/> Pause</button>}
                                                {!showPauseShortcut && canActOnThisConv && activeConv.intercept_mode === "paused" && <button disabled={!!convBusy} onClick={() => {
                                                    setHeadMenu(false); release(activeConv.id);
                                                }}>▶ Resume</button>}
                                                {!queueChatActions && activeConv.intercept_mode === "human" && !activeConv.assigned_agent_id && canHandleConversations && <button disabled={!!convBusy} onClick={() => {
                                                    setHeadMenu(false); intercept(activeConv.id);
                                                }}><Hand size={15} aria-hidden/> Pick up</button>}
                                                {!queueChatActions && convOwnedByOther && canOverride && <button disabled={!!convBusy} onClick={() => {
                                                    setHeadMenu(false); intercept(activeConv.id);
                                                }}><Hand size={15} aria-hidden/> Take over</button>}
                                                {canActOnThisConv && (!actionPreview || !canAssignConversation(activeConv) ||
                                                    inlineAssignment || inlineHandoff || desktopDelivery) && (
                                                    <button
                                                            onClick={() => { setHeadMenu(false); setTransferModal(activeConv.id); }}>
                                                        <UsersRound size={15} aria-hidden/> Hand to a colleague
                                                    </button>
                                                )}
                                                {reviewPreview && !queueChatActions && canHandleConversations && <button onClick={() => {
                                                    setHeadMenu(false); setNoteEditSignal((n) => n + 1);
                                                }}><StickyNote size={15} aria-hidden/> Add internal note</button>}
                                                <button onClick={() => {
                                                    setHeadMenu(false); setNeemaTool({id:activeConv.id, mode:"ask"});
                                                }}><Sparkles size={15} aria-hidden/> Ask Neema</button>
                                                {canHandleConversations && <button onClick={() => {
                                                    setHeadMenu(false); setNeemaTool({id:activeConv.id, mode:"answer"});
                                                }}><MessageCircle size={15} aria-hidden/> Neema team answer</button>}
                                                <button aria-expanded={activityLogOpen} onClick={() => {
                                                    setHeadMenu(false); showActivity();
                                                }}><Activity size={15} aria-hidden/> Activity log</button>
                                                {isAdminOrSuper && (
                                                    <button data-danger
                                                            onClick={() => { setHeadMenu(false); setClearConfirm(true); }}>
                                                        Clear history
                                                    </button>
                                                )}
                                            </div>
                                    </>}
                                </div>
                            </div>
                            <SalesSummary key={JSON.stringify([activeConv.id, currentAgentId, canSeePayments, activeConv.person_id])}
                                id={activeConv.id} allowed={canSeePayments} usePanel={!profileDrawer}
                                panel={panelFacts?.id === activeConv.id ? panelFacts.facts : undefined}/>
                        </div>

                        {workspaceHold && !reviewPreview && <div className={sunrise.waitingBanner} role="status">
                            <div><strong>Waiting · {workspaceHold.reason}</strong>
                                <small>Automatic sales follow-ups are paused</small></div>
                            <span>{workspaceHold.check_in_at ? "Check-in" : "Pause until"} · {
                                new Date(workspaceHold.check_in_at || workspaceHold.until).toLocaleString(undefined, {
                                    month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZoneName: "short",
                                })
                            }</span>
                        </div>}
                        {!activePayment && !reviewPreview && <ThreadPayments key={activityScope} rows={evidence} partial={partialEvidence}/>}
                        {!phone && showCallHistoryEntry && !reviewPreview &&
                            <ConversationCallHistoryEntry calls={threadCalls} onOpen={() => openCallHistory(null)}/>}
                        {activePayment && !desktopPayments && <div className={sunrise.threadWorkspace}>
                            <PaymentReview key={paymentKey(activePayment) + ":" + activePayment.hub_id}
                                row={activePayment} inline canManage={canManageOrders} refresh={payments.refresh}
                                close={() => setPaymentSelection(undefined)} open={id => void openPayment(id)}/>
                        </div>}
                        <div className={reviewPreview ? sunrise.threadReviewSplit : "flex flex-col flex-1 min-h-0 relative"}
                            data-review-split={reviewPreview || undefined}>
                        <div ref={threadScrollRef}
                            onScroll={(e) => {
                                const el = e.currentTarget;
                                nearBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 120;
                                if (!fullDesk && el.scrollTop < 80) loadOlder();
                            }}
                            className="flex-1 overflow-y-auto px-3 sm:px-5 py-4 space-y-3 bg-[#f5f7f2] dark:bg-[#0b1424]"
                            data-thread-messages
                            aria-label={reviewPreview ? "Conversation history" : undefined}
                            role={reviewPreview ? "region" : undefined}
                            tabIndex={reviewPreview ? 0 : undefined}
                            style={{ paddingBottom: kbLift ? kbLift + 12 : undefined }}
                        >
                            {activeConvId && threadHasMore[activeConvId] && (
                                <div className="flex justify-center py-1">
                                    {loadingOlder ? (
                                        <div className="w-4 h-4 border-2 border-t-transparent rounded-full animate-spin"
                                             style={{ borderColor: "#c5d5bc", borderTopColor: "transparent" }} />
                                    ) : (
                                        <span className="text-[10px] text-stone-400 select-none">
                                            ↑ scroll for older messages
                                        </span>
                                    )}
                                </div>
                            )}
                            {threadLoading && (
                                <div className="flex justify-center py-8">
                                    <div className="w-5 h-5 border-2 border-t-transparent rounded-full animate-spin" style={{ borderColor: "#589b31", borderTopColor: "transparent" }} />
                                </div>
                            )}
                            {!threadLoading && threadError && activeMessages.length > 0 && (
                                <div role="status" className="sticky top-0 z-10 mx-auto mb-2 flex w-fit items-center gap-2 rounded-full px-3 py-1 text-xs"
                                    style={{ backgroundColor: "#fffbeb", color: "#92400e", border: "1px solid #fde68a" }}>
                                    <span>Couldn&apos;t refresh · showing saved messages</span>
                                    <button type="button" className="font-semibold underline"
                                        onClick={() => { if (activeConvId) loadMessages(activeConvId); }}>
                                        Retry
                                    </button>
                                </div>
                            )}
                            {!threadLoading && threadError && activeMessages.length === 0 && (
                                <div className="text-center py-12">
                                    <p className="text-[10px] mb-2" style={{ color: "#b45309" }}>
                                        Couldn&apos;t load this conversation.
                                    </p>
                                    <button
                                        onClick={() => { if (activeConvId) loadMessages(activeConvId); }}
                                        className="px-4 py-1.5 rounded-full text-xs font-semibold text-white active:scale-95"
                                        style={{ backgroundColor: "#f59e0b" }}
                                    >
                                        Try again
                                    </button>
                                </div>
                            )}
                            {!threadLoading && !threadError && activeMessages.length === 0 && (
                                <div className="text-center py-12" style={{ color: "#c5d5bc" }}>
                                    <p className="text-[10px]">No messages yet</p>
                                </div>
                            )}
                            {(() => {
                                // How many messages were unread when this thread was opened
                                const snap = unreadSnapshot[activeConvId] ?? 0;
                                // The divider sits before the first unread message
                                // ── Sort: escalation system events nudged just after their
                                // preceding inbound message so they always appear below it.
                                // (Calls older than the loaded page wait for it — threadItems.)
                                const sortedMessages = threadItems.filter((m) => !m.isNote);
                                const dividerIdx =
                                    snap > 0
                                        ? Math.max(
                                              0,
                                              sortedMessages.length - snap,
                                          )
                                        : -1;

                                // ── Dedup: only show the FIRST escalation/system-intercept per thread.
                                // Repeat media requests after the first escalation are suppressed.
                                let escalationShown = false;

                                // ── A comment thread reads like Facebook: the POST
                                // once, that customer's comments as a thread under it.
                                // Every inbound comment used to carry its own copy of
                                // the post card, so four comments on one reel pushed
                                // the same poster down the thread four times and the
                                // conversation itself off screen (owner, 2026-08-19).
                                // The card now appears where the post CHANGES; the run
                                // beneath it belongs to that post.
                                const postHeadFor = new Map<string, any>();
                                {
                                    let lastPostKey = "";
                                    for (const m of sortedMessages) {
                                        const c = (m as any).comment_context;
                                        // Our own public replies (reply_to) sit inside
                                        // the run — they must not break or restart it.
                                        if (!c || c.reply_to) continue;
                                        const key = String(c.post_id || c.permalink || c.title || "");
                                        if (!key) continue;
                                        if (key !== lastPostKey) {
                                            postHeadFor.set(String(m.id), c);
                                            lastPostKey = key;
                                        }
                                    }
                                }

                                // ── Day headings (Today / Yesterday / Mon 12 Sep) above the
                                // first item of each day — calls and messages alike, so a
                                // call pill's clock time always reads against its day.
                                let lastDay = "";
                                const renderItem = (msg: Message, idx: number): React.ReactNode => {
                                    const isInbound =
                                        msg.direction === "inbound";
                                    const isNote = msg.isNote;
                                    const showDivider =
                                        idx === dividerIdx && snap > 0;
                                    // Album members render inside the lead's collage.
                                    const album = albumOf.get(msg.id);
                                    if (album && !album.lead) return null;
                                    // A voicemail / call notice folded into its call card renders there.
                                    if (foldedIds.has(msg.id)) return null;

                                    // ── System event card ────────────────────
                                    if (msg.type === "system_event") {
                                        const kind = msg.event_kind ?? "";

                                        // ── Handoff / mode-change events live in the
                                        // Journey ONLY — keep them out
                                        // of the thread so the log isn't duplicated
                                        // inline (Released to AI, agent pickup, transfer,
                                        // approved draft). Escalation/flag cards stay
                                        // inline since they carry "why" context.
                                        const isAgentPickup =
                                            kind === "intercept" && !!msg.agent_name;
                                        if (
                                            kind === "release" ||
                                            kind === "transfer" ||
                                            kind === "approve_draft" ||
                                            isAgentPickup
                                        ) {
                                            // Preserve the "N new" divider if it happens
                                            // to land on a suppressed event.
                                            return showDivider ? (
                                                <div
                                                    key={msg.id}
                                                    className="flex items-center gap-2 my-1"
                                                >
                                                    <div className="flex-1 h-px bg-[#427425]/30" />
                                                    <span className="text-[10px] font-semibold text-[#427425] bg-[#e6f3d8] px-2 py-0.5 rounded-full whitespace-nowrap">
                                                        {snap} new {snap === 1 ? "message" : "messages"}
                                                    </span>
                                                    <div className="flex-1 h-px bg-[#427425]/30" />
                                                </div>
                                            ) : null;
                                        }

                                        // ── Escalated card ───────────────────
                                        // Shown when AI cannot handle (customer
                                        // request or media received).  Gives full
                                        // context so the agent understands why.
                                        if (kind === "escalated") {
                                            // Only show the first escalation; suppress repeats
                                            if (escalationShown) return null;
                                            escalationShown = true;
                                            const reasonText = msg.event_reason || "Neema could not continue — agent needed";
                                            return (
                                                <React.Fragment key={msg.id}>
                                                    {showDivider && (
                                                        <div className="flex items-center gap-2 my-1">
                                                            <div className="flex-1 h-px bg-[#427425]/30" />
                                                            <span className="text-[10px] font-semibold text-[#427425] bg-[#e6f3d8] px-2 py-0.5 rounded-full whitespace-nowrap">
                                                                {snap} new {snap === 1 ? "message" : "messages"}
                                                            </span>
                                                            <div className="flex-1 h-px bg-[#427425]/30" />
                                                        </div>
                                                    )}
                                                    <div className="flex flex-col items-center gap-1 my-2">
                                                        <div className="flex items-center gap-2 w-full">
                                                            <div className="flex-1 h-px bg-amber-200" />
                                                            <div className="flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-amber-50 border border-amber-200 flex-shrink-0">
                                                                <span className="w-1.5 h-1.5 rounded-full bg-amber-400 animate-pulse flex-shrink-0" />
                                                                <span className="text-[10px] font-semibold text-amber-700 whitespace-nowrap">Escalated to agent</span>
                                                                <span className="text-[10px] text-amber-400 whitespace-nowrap">· {msg.created_at ? timeAgo(msg.created_at) : ""}</span>
                                                            </div>
                                                            <div className="flex-1 h-px bg-amber-200" />
                                                        </div>
                                                        <p className="text-[10px] text-amber-600 text-center leading-relaxed max-w-[72%]">{reasonText}</p>
                                                    </div>
                                                </React.Fragment>
                                            );
                                        }

                                        // ── Flag card ────────────────────────
                                        // "Needs Attention" — shown as a compact
                                        // red pill when the conv is flagged.
                                        if (kind === "flag") {
                                            return (
                                                <React.Fragment key={msg.id}>
                                                    {showDivider && (
                                                        <div className="flex items-center gap-2 my-1">
                                                            <div className="flex-1 h-px bg-[#427425]/30" />
                                                            <span className="text-[10px] font-semibold text-[#427425] bg-[#e6f3d8] px-2 py-0.5 rounded-full whitespace-nowrap">
                                                                {snap} new {snap === 1 ? "message" : "messages"}
                                                            </span>
                                                            <div className="flex-1 h-px bg-[#427425]/30" />
                                                        </div>
                                                    )}
                                                    <FlagCard note={msg.event_reason} when={msg.created_at ? timeAgo(msg.created_at) : ""} />
                                                </React.Fragment>
                                            );
                                        }

                                        // ── Intercept card ───────────────────
                                        // Two cases:
                                        //  1. agent_name is null  → system auto-escalated
                                        //     (customer sent media, or requested media).
                                        //     Render the amber escalation card so agents
                                        //     understand WHY the conv is now human-mode.
                                        //  2. agent_name is set   → a real agent picked up.
                                        //     Render the named purple pickup pill.
                                        if (kind === "intercept") {
                                            // ── Case 1: system / media escalation ──
                                            if (!msg.agent_name) {
                                                // Only show the first escalation; suppress repeats
                                                if (escalationShown) return null;
                                                escalationShown = true;
                                                const hasInboundMedia = sortedMessages
                                                    .slice(0, idx)
                                                    .some(
                                                        (m) =>
                                                            m.direction === "inbound" &&
                                                            !!m.media_type,
                                                    );
                                                const reasonText =
                                                    msg.event_reason ||
                                                    (hasInboundMedia
                                                        ? "Media received — Neema cannot open it"
                                                        : "Neema could not continue — agent needed");

                                                return (
                                                    <React.Fragment key={msg.id}>
                                                        {showDivider && (
                                                            <div className="flex items-center gap-2 my-1">
                                                                <div className="flex-1 h-px bg-[#427425]/30" />
                                                                <span className="text-[10px] font-semibold text-[#427425] bg-[#e6f3d8] px-2 py-0.5 rounded-full whitespace-nowrap">
                                                                    {snap} new {snap === 1 ? "message" : "messages"}
                                                                </span>
                                                                <div className="flex-1 h-px bg-[#427425]/30" />
                                                            </div>
                                                        )}
                                                        <div className="flex flex-col items-center gap-1 my-2">
                                                            <div className="flex items-center gap-2 w-full">
                                                                <div className="flex-1 h-px bg-amber-200" />
                                                                <div className="flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-amber-50 border border-amber-200 flex-shrink-0">
                                                                    <span className="w-1.5 h-1.5 rounded-full bg-amber-400 animate-pulse flex-shrink-0" />
                                                                    <span className="text-[10px] font-semibold text-amber-700 whitespace-nowrap">Escalated to agent</span>
                                                                    <span className="text-[10px] text-amber-400 whitespace-nowrap">· {msg.created_at ? timeAgo(msg.created_at) : ""}</span>
                                                                </div>
                                                                <div className="flex-1 h-px bg-amber-200" />
                                                            </div>
                                                            <p className="text-[10px] text-amber-600 text-center leading-relaxed max-w-[72%]">{reasonText}</p>
                                                        </div>
                                                    </React.Fragment>
                                                );
                                            }

                                            // ── Case 2: named agent pickup ──────
                                            const agentInitials = msg.agent_name
                                                .split(" ")
                                                .map((w: string) => w[0])
                                                .join("")
                                                .slice(0, 2)
                                                .toUpperCase();
                                            return (
                                                <React.Fragment key={msg.id}>
                                                    {showDivider && (
                                                        <div className="flex items-center gap-2 my-1">
                                                            <div className="flex-1 h-px bg-[#427425]/30" />
                                                            <span className="text-[10px] font-semibold text-[#427425] bg-[#e6f3d8] px-2 py-0.5 rounded-full whitespace-nowrap">
                                                                {snap} new {snap === 1 ? "message" : "messages"}
                                                            </span>
                                                            <div className="flex-1 h-px bg-[#427425]/30" />
                                                        </div>
                                                    )}
                                                    <div className="flex items-center gap-2 my-3">
                                                        <div className="flex-1 h-px bg-purple-100" />
                                                        <div className="flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-purple-50 border border-purple-200">
                                                            <div className="w-4 h-4 rounded-full bg-purple-200 flex items-center justify-center text-[10px] font-bold text-purple-800 flex-shrink-0">
                                                                {agentInitials}
                                                            </div>
                                                            <span className="text-[10px] font-semibold text-purple-800 whitespace-nowrap">
                                                                {msg.agent_name} picked up
                                                            </span>
                                                            <span className="text-[10px] text-purple-400 whitespace-nowrap">· {msg.created_at ? timeAgo(msg.created_at) : ""}</span>
                                                        </div>
                                                        <div className="flex-1 h-px bg-purple-100" />
                                                    </div>
                                                </React.Fragment>
                                            );
                                        }

                                        // ── WhatsApp call ────────────────────
                                        if (kind === "call") {
                                            return (
                                                <React.Fragment key={msg.id}>
                                                    {showDivider && (
                                                        <div className="flex items-center gap-2 my-1">
                                                            <div className="flex-1 h-px bg-[#427425]/30" />
                                                            <span className="text-[10px] font-semibold text-[#427425] bg-[#e6f3d8] px-2 py-0.5 rounded-full whitespace-nowrap">
                                                                {snap} new {snap === 1 ? "message" : "messages"}
                                                            </span>
                                                            <div className="flex-1 h-px bg-[#427425]/30" />
                                                        </div>
                                                    )}
                                                    <CallCard msg={msg}
                                                        voicemail={msg.call ? voicemailByCall.get(msg.call.call_id) ?? null : null}
                                                        notices={msg.call ? noticesByCall.get(msg.call.call_id) : undefined}
                                                        onOpenDetails={openCallHistory}
                                                        onUseReply={putInComposer} composerReady={canCompose} onToast={onToast} />
                                                </React.Fragment>
                                            );
                                        }

                                        // ── Release / Transfer / other ───────
                                        // Simple centred pill for mode changes
                                        // that don't need extra elaboration.
                                        const genericPillStyle: Record<string, string> = {
                                            release:      "bg-blue-50 border-blue-200 text-blue-700",
                                            transfer:     "bg-indigo-50 border-indigo-200 text-indigo-700",
                                            approve_draft: "bg-green-50 border-green-200 text-green-700",
                                        };
                                        const pillStyle = genericPillStyle[kind] ?? "bg-stone-100 border-stone-200 text-stone-600";

                                        return (
                                            <React.Fragment key={msg.id}>
                                                {showDivider && (
                                                    <div className="flex items-center gap-2 my-1">
                                                        <div className="flex-1 h-px bg-[#427425]/30" />
                                                        <span className="text-[10px] font-semibold text-[#427425] bg-[#e6f3d8] px-2 py-0.5 rounded-full whitespace-nowrap">
                                                            {snap} new {snap === 1 ? "message" : "messages"}
                                                        </span>
                                                        <div className="flex-1 h-px bg-[#427425]/30" />
                                                    </div>
                                                )}
                                                <div className="flex items-center gap-2 my-2">
                                                    <div className="flex-1 h-px bg-stone-200" />
                                                    <div className={`flex items-center gap-1.5 px-2.5 py-1 rounded-full border whitespace-nowrap ${pillStyle}`}>
                                                        <span className="text-[10px] font-semibold">{msg.text}</span>
                                                        {msg.created_at && <span className="text-[10px] opacity-60">· {timeAgo(msg.created_at)}</span>}
                                                    </div>
                                                    <div className="flex-1 h-px bg-stone-200" />
                                                </div>
                                            </React.Fragment>
                                        );
                                    }

                                    // ── Things that HAPPENED in the chat (a call-permission
                                    // tap, a number change, a first open): a centred line,
                                    // not a bubble the customer "said".
                                    const eventKind = !isNote && msg.meta ? viewForRow(msg) : null;
                                    if (eventKind?.centred) {
                                        return (
                                            <React.Fragment key={msg.id ?? `msg-${idx}`}>
                                                {showDivider && (
                                                    <div className="flex items-center gap-2 my-1">
                                                        <div className="flex-1 h-px bg-[#427425]/30" />
                                                        <span className="text-[10px] font-semibold text-[#427425] bg-[#e6f3d8] px-2 py-0.5 rounded-full whitespace-nowrap">
                                                            {snap} new {snap === 1 ? "message" : "messages"}
                                                        </span>
                                                        <div className="flex-1 h-px bg-[#427425]/30" />
                                                    </div>
                                                )}
                                                <MessageKindPill view={eventKind} at={msg.created_at} />
                                            </React.Fragment>
                                        );
                                    }

                                    if (isNote) {
                                        return (
                                            <React.Fragment
                                                key={msg.id ?? `msg-${idx}`}
                                            >
                                                {showDivider && (
                                                    <div className="flex items-center gap-2 my-1">
                                                        <div className="flex-1 h-px bg-[#427425]/30" />
                                                        <span className="text-[10px] font-semibold text-[#427425] bg-[#e6f3d8] px-2 py-0.5 rounded-full whitespace-nowrap">
                                                            {snap} new{" "}
                                                            {snap === 1
                                                                ? "message"
                                                                : "messages"}
                                                        </span>
                                                        <div className="flex-1 h-px bg-[#427425]/30" />
                                                    </div>
                                                )}
                                                <div className="flex justify-center">
                                                    <div className="max-w-[85%] w-full rounded-xl px-3 py-2 bg-amber-50 border border-amber-200 border-dashed">
                                                        <div className="flex items-center gap-1.5 mb-1">
                                                            <span className="text-amber-500 text-xs">
                                                                📝
                                                            </span>
                                                            <span className="text-[10px] font-semibold text-amber-600 uppercase tracking-wide">
                                                                Internal Note
                                                            </span>
                                                        </div>
                                                        <p className="text-xs text-amber-800 leading-relaxed whitespace-pre-wrap">
                                                            {msg.text}
                                                        </p>
                                                        <div className="text-[10px] text-amber-400 mt-1">
                                                            {msg.created_at
                                                                ? timeAgo(
                                                                      msg.created_at,
                                                                  )
                                                                : ""}
                                                        </div>
                                                    </div>
                                                </div>
                                            </React.Fragment>
                                        );
                                    }

                                    return (
                                        <React.Fragment
                                            key={msg.id ?? `msg-${idx}`}
                                        >
                                            {showDivider && (
                                                <div className="flex items-center gap-2 my-1">
                                                    <div className="flex-1 h-px bg-[#427425]/30" />
                                                    <span className="text-[10px] font-semibold text-[#427425] bg-[#e6f3d8] px-2 py-0.5 rounded-full whitespace-nowrap">
                                                        {snap} new{" "}
                                                        {snap === 1
                                                            ? "message"
                                                            : "messages"}
                                                    </span>
                                                    <div className="flex-1 h-px bg-[#427425]/30" />
                                                </div>
                                            )}
                                            {postHeadFor.has(String(msg.id)) && (
                                                <div className="flex justify-start mt-3 mb-1">
                                                    <div className="w-full max-w-[75%]">
                                                        <CommentContextCard
                                                            ctx={postHeadFor.get(String(msg.id))}
                                                            isInbound={true}
                                                            channel={activeConv?.channel}
                                                            heading="Your post — their comments below"
                                                        />
                                                    </div>
                                                </div>
                                            )}
                                            <div
                                                className={`flex ${isInbound ? "justify-start" : "justify-end"}`}
                                                {...makeSwipeHandlers(msg)}
                                            >
                                                <div data-chat-bubble
                                                    className={`rounded-2xl text-xs ${
                                                        (msg as any)
                                                            .media_type &&
                                                        (msg as any)
                                                            .media_type !==
                                                            "note" &&
                                                        (msg as any)
                                                            .media_url &&
                                                        (msg as any).media_type
                                                            .startsWith
                                                            ? "p-1.5 max-w-[65%]"
                                                            : "px-3 sm:px-4 py-2.5 max-w-[84%] sm:max-w-[75%] text-[10px]"
                                                    } ${
                                                        isInbound
                                                            ? "bg-white text-[#1c2917] dark:bg-[#21364a] dark:text-slate-100 rounded-tl-sm"
                                                            : msg.sender ===
                                                                "ai"
                                                              ? "bg-[#1e293b] text-white rounded-tr-sm"
                                                              : "bg-[#2ad113] text-[#0a2e05] rounded-tr-sm"
                                                    }`}
                                                    style={{
                                                        border: isInbound ? "1px solid rgba(121, 146, 137, .18)" : "none",
                                                        boxShadow: "0 1px 2px rgba(0,0,0,0.04)",
                                                    }}
                                                >
                                                    {!isInbound && (
                                                        <div className="text-[10px] opacity-70 mb-1 font-medium uppercase tracking-wide">
                                                            {msg.sender === "ai"
                                                                ? "Neema"
                                                                : (msg as any)
                                                                        .agent_name
                                                                  ? (msg as any)
                                                                        .agent_name
                                                                  : "Agent"}
                                                        </div>
                                                    )}
                                                    {/* Quoted message this bubble replies to */}
                                                    {msg.reply_to && (() => {
                                                        // WhatsApp-style quote: text left, and when the quoted
                                                        // message is an image, its real thumbnail on the right —
                                                        // never an "[image]" placeholder.
                                                        const qImg = msg.reply_to.media_type === "image" && msg.reply_to.media_url
                                                            ? msg.reply_to.media_url : null;
                                                        const rawQ = (templatePreview(msg.reply_to.text, ["ai", "human_agent"].includes(msg.reply_to.sender ?? "") ? "outbound" : "inbound") || "").trim();
                                                        const qText = rawQ && rawQ !== "[image]"
                                                            ? rawQ
                                                            : qImg ? "📷 Photo"
                                                            : msg.reply_to.media_type ? `[${msg.reply_to.media_type}]` : "(media)";
                                                        return (
                                                        <div
                                                            className="mb-1.5 pl-2 pr-1 rounded-sm border-l-2 flex items-center gap-2"
                                                            style={{
                                                                borderColor: isInbound ? "#589b31" : "rgba(255,255,255,0.55)",
                                                                backgroundColor: isInbound ? "#f2f7ee" : "rgba(255,255,255,0.14)",
                                                            }}
                                                        >
                                                            <div className="flex-1 min-w-0">
                                                                <div className="text-[10px] font-semibold uppercase tracking-wide opacity-70 px-1 pt-0.5">
                                                                    {msg.reply_to.sender === "user"
                                                                        ? "Customer"
                                                                        : msg.reply_to.sender === "ai"
                                                                          ? "Neema"
                                                                          : "You"}
                                                                </div>
                                                                <div className="text-[10px] opacity-80 px-1 pb-1 whitespace-pre-wrap line-clamp-2">
                                                                    {qText}
                                                                </div>
                                                            </div>
                                                            {qImg && (
                                                                <img
                                                                    src={qImg}
                                                                    alt="quoted"
                                                                    className="w-10 h-10 rounded object-cover flex-shrink-0 my-1 mr-0.5"
                                                                />
                                                            )}
                                                        </div>
                                                        );
                                                    })()}
                                                    {(() => {
                                                        // ── Facebook/IG comment ──
                                                        // Show the source-post card
                                                        // so the agent knows what the
                                                        // comment is replying to. Also
                                                        // covers legacy rows whose text
                                                        // still carries a "[comment]"
                                                        // prefix (no context captured).
                                                        const cctx = (msg as any)
                                                            .comment_context as
                                                            | {
                                                                  post_id?: string;
                                                                  title?: string;
                                                                  permalink?: string;
                                                                  thumb?: string;
                                                                  media_type?: string;
                                                                  has_video?: boolean;
                                                                  reply_to?: string;
                                                              }
                                                            | null
                                                            | undefined;
                                                        const rawText = msg.text ?? "";
                                                        // Our public reply to a comment: render it threaded
                                                        // (↳ indented) so it reads as a reply under the comment.
                                                        if (cctx?.reply_to) {
                                                            return (
                                                                <div className="flex gap-1.5 pl-2 border-l-2 border-amber-300/60">
                                                                    <span className="text-amber-400 select-none">↳</span>
                                                                    <p className="leading-relaxed whitespace-pre-wrap">
                                                                        {formatWa(msg.text)}
                                                                    </p>
                                                                </div>
                                                            );
                                                        }
                                                        // An inbound comment: the source-post card + the comment.
                                                        const isComment =
                                                            !!(cctx && (cctx.title || cctx.post_id)) ||
                                                            rawText.startsWith("[comment]");
                                                        if (isComment) {
                                                            const body = rawText.replace(
                                                                /^\[comment\]\s*/,
                                                                "",
                                                            );
                                                            return (
                                                                <div className="flex flex-col gap-1.5">
                                                                    {body && (
                                                                        <p className="leading-relaxed whitespace-pre-wrap">
                                                                            {formatWa(body)}
                                                                        </p>
                                                                    )}
                                                                </div>
                                                            );
                                                        }
                                                        const mt = (msg as any)
                                                            .media_type as
                                                            | string
                                                            | null
                                                            | undefined;
                                                        const mu = (msg as any)
                                                            .media_url as
                                                            | string
                                                            | null
                                                            | undefined;
                                                        if (!mt || !mu) {
                                                            // A media message whose URL never landed would
                                                            // otherwise show as a bare "[image]" — say what
                                                            // was sent and offer to fetch it back.
                                                            const kind = mt === "video" ? "video"
                                                                : mt === "image" ? "image" : null;
                                                            if (kind && !mu) {
                                                                return (
                                                                    <MediaFallback
                                                                        kind={kind}
                                                                        messageId={String(msg.id)}
                                                                        isInbound={isInbound}
                                                                        onRecovered={() => { if (activeConvId) loadMessages(activeConvId, true); }}
                                                                    />
                                                                );
                                                            }
                                                            // A non-plain message drawn as what it IS
                                                            // (a location, a contact, a reaction, a
                                                            // cart …); a type WhatsApp won't show us —
                                                            // or an old empty / warning row — as a calm
                                                            // card that names it. Never a bare warning.
                                                            const kindCard = viewForRow(msg);
                                                            if (kindCard) {
                                                                return <MessageKindCard view={kindCard} isInbound={isInbound} />;
                                                            }
                                                            // An unprompted outbound (a follow-up, a template, a
                                                            // reminder) says so under its text, with Meta's
                                                            // delivery status when one was reported.
                                                            const summary = templateSummary(msg.text, msg.direction);
                                                            const badge = !isInbound ? outreachBadge(msg.meta, !!summary) : null;
                                                            if (summary) return <TemplateBubble summary={summary} badge={badge} ai={msg.sender === "ai"}/>;
                                                            return (
                                                                <>
                                                                    <p className="leading-relaxed whitespace-pre-wrap">
                                                                        {formatWa(msg.text)}
                                                                    </p>
                                                                    {badge && (
                                                                        <p className="mt-1 text-[10px] leading-snug"
                                                                            title={badge.detail}
                                                                            style={{ color: msg.sender === "ai" ? (badge.tone === "warn" ? "#fcd34d" : "#cbd5e1") : "#0a2e05" }}>
                                                                            {badge.label}
                                                                            {badge.detail ? ` · ${badge.detail}` : ""}
                                                                        </p>
                                                                    )}
                                                                </>
                                                            );
                                                        }
                                                        if (
                                                            mt === "image" ||
                                                            mt.startsWith?.(
                                                                "image/",
                                                            )
                                                        ) {
                                                            // A sticker is an emoji-sized reaction, not a
                                                            // product photo: drawn small, no analysis toggle.
                                                            if (msg.meta?.kind === "sticker") {
                                                                return (
                                                                    <figure className="flex flex-col items-start gap-0.5">
                                                                        <img src={mu} alt="Sticker" loading="lazy"
                                                                            className="w-28 h-28 object-contain" />
                                                                        <figcaption className="text-[10px]" style={{ color: isInbound ? "#78716c" : "inherit" }}>
                                                                            Sticker
                                                                        </figcaption>
                                                                    </figure>
                                                                );
                                                            }
                                                            if (album?.lead) {
                                                                const items = albumItemsOf(album.items);
                                                                return (
                                                                    <AlbumGrid
                                                                        items={items}
                                                                        onOpen={(i) => setAlbumViewer({ items, start: i })}
                                                                    />
                                                                );
                                                            }
                                                            // media_caption = GPT-4o image analysis
                                                            // (Product Image Recognition sub-workflow).
                                                            // msg.text = customer's own caption only.
                                                            //
                                                            // Guard: suppress imgCaption when msg.text
                                                            // is identical to media_caption, or starts
                                                            // with the analysis content. This happens on
                                                            // legacy rows where the analysis leaked into
                                                            // the text field before the field-mapping fix.
                                                            // In that case the analysis should only appear
                                                            // via the collapsible toggle, never as a
                                                            // visible caption below the image.
                                                            const imgAnalysis =
                                                                ((msg as any).media_caption as
                                                                    | string
                                                                    | null
                                                                    | undefined) ?? null;
                                                            const rawText = msg.text ?? "";
                                                            const imgCaption = (() => {
                                                                if (!rawText) return null;
                                                                // Bracket placeholders are never real captions
                                                                if (rawText.startsWith("[")) return null;
                                                                // Text IS the analysis — no user caption was added
                                                                if (imgAnalysis && rawText.trim() === imgAnalysis.trim()) return null;
                                                                // Text STARTS WITH the analysis — legacy leak
                                                                if (imgAnalysis && rawText.trim().startsWith(imgAnalysis.trim().slice(0, 40))) return null;
                                                                return rawText;
                                                            })();
                                                            return (
                                                                <ImageBubble
                                                                    src={mu}
                                                                    analysis={imgAnalysis}
                                                                    caption={imgCaption}
                                                                    isInbound={isInbound}
                                                                    messageId={String(msg.id)}
                                                                />
                                                            );
                                                        }
                                                        if (
                                                            mt === "video" ||
                                                            mt.startsWith?.(
                                                                "video/",
                                                            )
                                                        ) {
                                                            return (
                                                                <VideoBubble
                                                                    src={mu}
                                                                    caption={msg.text && !msg.text.startsWith("[") ? msg.text : null}
                                                                    isInbound={isInbound}
                                                                    messageId={String(msg.id)}
                                                                />
                                                            );
                                                        }
                                                        if (
                                                            mt === "audio" ||
                                                            mt.startsWith?.(
                                                                "audio/",
                                                            )
                                                        ) {
                                                            // inbound : transcription = msg.text — the API's
                                                            //   voice_notes writes the verbatim transcript there
                                                            //   (status in transcript_status, English in translation).
                                                            // outbound: text    = full AI reply (transcript label)
                                                            //           caption = cart summary
                                                            const transcription = isInbound
                                                                ? (msg.text && !msg.text.startsWith("[") ? msg.text : null)
                                                                : (msg.text && !msg.text.startsWith("[") ? msg.text : null);
                                                            const cartText = !isInbound
                                                                ? ((msg as any).media_caption as string | null | undefined) ?? null
                                                                : null;
                                                            return (
                                                                <AudioBubble
                                                                    src={mu}
                                                                    transcription={transcription}
                                                                    cartText={cartText}
                                                                    isInbound={isInbound}
                                                                    status={msg.transcript_status}
                                                                    note={msg.transcript_note}
                                                                    translation={msg.translation}
                                                                    translatedFrom={msg.translated_from}
                                                                />
                                                            );
                                                        }
                                                        return (
                                                            <DocumentBubble
                                                                url={mu}
                                                                name={(msg as any).filename || msg.text || ""}
                                                                mime={(msg as any).mime_type || null}
                                                            />
                                                        );
                                                    })()}
                                                    {/* Reading glass: English under a foreign message —
                                                        the customer's Bulgarian AND Neema's mirrored reply
                                                        alike — so the human can follow the whole sale. */}
                                                    {(msg as any).translation && !(isInbound && msg.media_type === "audio") && (
                                                        <div
                                                            className={`mt-1.5 pt-1 text-[10px] leading-relaxed italic whitespace-pre-wrap border-t border-dashed ${
                                                                isInbound
                                                                    ? "text-stone-500 border-stone-200 dark:text-slate-300 dark:border-slate-600"
                                                                    : msg.sender === "ai"
                                                                      ? "text-white/70 border-white/25"
                                                                      : "text-[#0a2e05]/70 border-[#0a2e05]/25"
                                                            }`}
                                                        >
                                                            <span className="not-italic mr-1 select-none opacity-80">🌐</span>
                                                            {(msg as any).translation}
                                                            {(msg as any).translated_from && (
                                                                <span className="ml-1.5 text-[10px] uppercase tracking-wide opacity-60 not-italic">
                                                                    {(msg as any).translated_from}
                                                                </span>
                                                            )}
                                                        </div>
                                                    )}
                                                    {msg.private_reply && privateReplyAnchors.get(msg.private_reply.comment_id) === msg.id && (
                                                        <PrivateCommentReply reply={msg.private_reply} onOpenThread={openPrivateMessenger} />
                                                    )}
                                                    <div
                                                        className={`text-[10px] mt-1 flex items-center gap-2 ${isInbound ? "text-[#526b5f] dark:text-slate-300" : "opacity-75 justify-end"}`}
                                                    >
                                                        {/* Still on its way: say so instead of a time, so a
                                                            slow send is never mistaken for a sent one. */}
                                                        {String(msg.id).startsWith("optimistic-") ? (
                                                            <span className="inline-flex items-center gap-1" role="status">
                                                                <span className="w-2.5 h-2.5 border-[1.5px] border-current border-t-transparent rounded-full animate-spin" />
                                                                Sending…
                                                            </span>
                                                        ) : msg.created_at
                                                            ? timeAgo(
                                                                  msg.created_at,
                                                              )
                                                            : ""}
                                                        {/* Reply to this message — a threaded
                                                            quote (native on WhatsApp). */}
                                                        {isInbound && (msg.text || "").trim() && (
                                                            <button
                                                                onClick={() => beginReplyTo(msg)}
                                                                title="Reply to this message"
                                                                className="text-inherit hover:underline font-medium"
                                                            >
                                                                ↩ Reply
                                                            </button>
                                                        )}
                                                    </div>
                                                </div>
                                            </div>
                                        </React.Fragment>
                                    );
                                };
                                return sortedMessages.map((msg, idx) => {
                                    const node = renderItem(msg, idx);
                                    if (node === null || node === undefined || node === false) return null;
                                    const d = dayKey(msg.created_at);
                                    const newDay = !!d && d !== lastDay;
                                    if (d) lastDay = d;
                                    // Always the same wrapper (keyed by the item), so a heading
                                    // appearing above it after an older page loads never remounts it.
                                    return (
                                        <React.Fragment key={String(msg.id ?? `msg-${idx}`)}>
                                            {newDay && (
                                                <div className="flex justify-center pt-1" role="separator" aria-label={dayLabel(msg.created_at)}>
                                                    <span className="text-[10px] font-semibold px-2.5 py-0.5 rounded-full bg-white border select-none text-stone-600 border-[#e2e8e0] dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700">
                                                        {dayLabel(msg.created_at)}
                                                    </span>
                                                </div>
                                            )}
                                            {msg.created_at && msg.type !== "system_event" && !msg.call
                                                ? <div data-activity-message-at={msg.created_at} data-activity-message-id={msg.id}>{node}</div> : node}
                                        </React.Fragment>
                                    );
                                });
                            })()}
                            <div ref={messagesEndRef} />
                        </div>

                        {reviewPreview && <section className={sunrise.threadReviewPane}
                            aria-label={paymentPreview ? (verifiedPaid ? "Paid transaction" : "Payment review") :
                                actionPreview ? "Action needed" : "Completed purchases"} tabIndex={0}>
                            {paymentPreview && <div className={sunrise.pendingReview}>
                                {verifiedPaid ? <PaidReceipt row={paymentPreview} canManage={canManageOrders}
                                    linkedClaim={shownReport?.linked_by_staff ? shownReport.claim_id : undefined}
                                    refresh={payments.refresh}/> :
                                    <PaymentReview key={paymentKey(paymentPreview) + ":" + paymentPreview.hub_id}
                                        row={paymentPreview} inline canManage={canManageOrders} refresh={payments.refresh}
                                        close={() => setPaymentSelection(undefined)} open={id => void openPayment(id)}/>}
                                <PaymentHistoryCard key={paymentKey(paymentPreview)} selected={paymentPreview} evidence={reviewPayments}
                                    partial={partialEvidence} open={id => void openActivityChat(id, null)}/>
                                {!verifiedPaid && shownReport && <section className={sunrise.workspaceCard} aria-label="Conversation event">
                                    <h2>Conversation event</h2>
                                    <div className={sunrise.paymentEventHead}><strong>Customer message</strong>
                                        <span data-payment-tag>{CHANNEL_CONFIG[activeConv.channel as Channel]?.label ?? activeConv.channel}</span>
                                    </div>
                                    <blockquote className={sunrise.paymentQuote}>{shownReport.quote}</blockquote>
                                    <button className={sunrise.workspaceContextLink} type="button"
                                        onClick={() => void openActivityChat(shownReport.conversation_id, shownReport.at)}>Open report chat</button>
                                </section>}
                            </div>}
                            {actionPreview && <div className={sunrise.pendingReview}>
                                {inlineAssignment ? assignmentCard : inlineHandoff ? <section className={sunrise.workspaceCard} aria-label="Review handoff">
                                    <h2>{reviewCanClaim ? "Take over conversation?" : "Request handoff"}</h2>
                                    {handoffContent}
                                </section> : desktopDelivery ? <section className={sunrise.workspaceCard} aria-label="Resolve delivery exception">
                                    <h2>Resolve delivery exception</h2>
                                    <DeliveryDecision key={activeConv.id} inline message={activeConv.last_message}
                                        cancel={() => setInboxReview(undefined)}
                                        onDraft={text => openDeliveryDraft(activeConv.id, text)}
                                        assign={canAssignConversation(activeConv) ? () => setTransferModal(activeConv.id) : undefined}/>
                                </section> : <section className={sunrise.workspaceCard} aria-labelledby="inbox-action-needed">
                                    <h2 id="inbox-action-needed">Action needed</h2>
                                    <dl className={sunrise.staffFacts}>
                                        <div><dt>Current assignment</dt><dd>{currentHandoffOwner}</dd></div>
                                        <div><dt>Automation</dt><dd>{activeConv.intercept_mode === "ai" ? "Neema is handling replies." : "Automated replies are paused."}</dd></div>
                                    </dl>
                                    <div className={`${sunrise.paymentSheetActions} ${sunrise.actionNeededButtons}`}>
                                        {canHandleConversations && <button type="button" data-primary
                                            onClick={() => setInboxReview({id: activeConv.id, kind: "delivery"})}>Review delivery request</button>}
                                        {canAssignConversation(activeConv) && <button type="button"
                                            onClick={() => setTransferModal(activeConv.id)}>Assign to teammate</button>}
                                        {canHandleConversations && convOwnedByOther && !canOverride &&
                                            <button type="button" onClick={() => reviewHandoff(activeConv.id)}>Request handoff</button>}
                                    </div>
                                </section>}
                            </div>}
                            {repeatPreview && <div className={sunrise.pendingReview}>
                                <section className={sunrise.workspaceCard} aria-label="Returning customer">
                                    <h2>{repeatCount == null ? "Completed purchases" : `${repeatCount} completed ${repeatCount === 1 ? "purchase" : "purchases"}`}</h2>
                                </section>
                                <section id="inbox-purchase-history" tabIndex={-1} className={sunrise.workspaceCard} aria-label="Purchase history">
                                    <h2><Package size={17} aria-hidden/> Purchase history</h2>
                                    <PurchaseHistory history={repeatHistory}/>
                                </section>
                            </div>}
                        </section>}
                        </div>
                        {reviewPreview && !canCompose && <div className={sunrise.pendingReply}>
                            <span>{activeConv.intercept_mode === "ai" ? "Neema is handling replies." : "Open chat to view reply options."}</span>
                            <button type="button" onClick={() => void openActivityChat(activeConv.id, null)}>Open chat</button>
                        </div>}
                        {/* Reply box — shown when agent owns the conv, or is admin/superuser (canCompose) */}
                        {activeConv.intercept_mode === "human" &&
                            (activeConv.assigned_agent_id === currentAgentId ||
                                adminHere) && (
                                <div
                                    className="px-3 sm:px-4 pt-2.5 bg-white/95 dark:bg-[#101b30] border-t border-[#edf0ea] dark:border-slate-700 backdrop-blur-sm relative z-30"
                                    style={{
                                        // Riding above the keyboard earns a real
                                        // shadow; at rest it sits flush.
                                        boxShadow: kbLift
                                            ? "0 -8px 24px rgba(0,0,0,0.10)"
                                            : "0 -1px 0 rgba(0,0,0,0.02)",
                                        paddingBottom: kbLift
                                            ? 10
                                            : "max(env(safe-area-inset-bottom), 12px)",
                                        transform: kbLift ? `translateY(-${kbLift}px)` : undefined,
                                        transition: "transform 160ms ease-out, box-shadow 160ms ease-out",
                                        willChange: "transform",
                                    }}
                                >
                                    {/* A colleague asked for this chat: the holder (or the
                                        super admin) hands it over or keeps it. */}
                                    {activeConv.handover_request &&
                                        (isOwner || canOverride) && (
                                        <div className="mb-2 flex flex-wrap items-center gap-2 px-3 py-2 rounded-xl"
                                             style={{ background: "#fff7e6", border: "1px solid #f5d08a" }}>
                                            <span className="text-xs flex-1" style={{ color: "#8a5a00" }}>
                                                🤝 <strong>{activeConv.handover_request.from_agent_name}</strong> asks for this chat.
                                            </span>
                                            <Btn small variant="primary" disabled={!!convBusy}
                                                 onClick={() => answerHandover(activeConv.id, activeConv.handover_request!.id, true)}>
                                                Hand over
                                            </Btn>
                                            <Btn small variant="secondary" disabled={!!convBusy}
                                                 onClick={() => answerHandover(activeConv.id, activeConv.handover_request!.id, false)}>
                                                Keep
                                            </Btn>
                                        </div>
                                    )}
                                    {/* Someone else holds this chat: the super admin may
                                        still reply, and sending takes it over. */}
                                    {convOwnedByOther && (
                                        <p className="mb-2 text-xs" style={{ color: "#8a9e80" }}>
                                            🔓 {activeConv.assigned_agent_name ?? "Another agent"} has this chat — sending takes it over (noted in the timeline).
                                        </p>
                                    )}
                                    {/* ── AI Draft pill — shown when a draft exists but panel is collapsed */}
                                    {draftVisible && !draftExpanded && (
                                        <button
                                            onClick={() =>
                                                setDraftExpanded(true)
                                            }
                                            className="mb-2 w-full flex items-center gap-2 px-3 py-2 rounded-xl bg-blue-50 border border-blue-200 hover:bg-blue-100 transition-colors text-left"
                                        >
                                            <span className="text-blue-500 text-[10px] flex-shrink-0">
                                                🤖
                                            </span>
                                            <span className="text-xs font-semibold text-blue-700 flex-1">
                                                Neema has a draft ready
                                            </span>
                                            <span className="text-[10px] text-blue-400 flex-shrink-0">
                                                Tap to review ↑
                                            </span>
                                        </button>
                                    )}

                                    {/* ── AI Draft panel — shown when expanded */}
                                    {draftVisible && draftExpanded && (
                                        <div className="mb-2 rounded-xl bg-blue-50 border border-blue-200 overflow-hidden">
                                            {/* Header */}
                                            <div className="flex items-center justify-between px-3 py-2 border-b border-blue-100">
                                                <div className="flex items-center gap-1.5">
                                                    <span className="text-blue-500 text-[10px]">
                                                        🤖
                                                    </span>
                                                    <p className="text-xs font-semibold text-blue-700">
                                                        Neema&apos;s draft
                                                    </p>
                                                </div>
                                                <div className="flex items-center gap-1">
                                                    <button
                                                        onClick={() =>
                                                            setDraftEditing(
                                                                (e) => !e,
                                                            )
                                                        }
                                                        className="text-[10px] text-blue-500 hover:text-blue-700 px-2 py-0.5 rounded border border-blue-200 hover:border-blue-400 transition-colors"
                                                    >
                                                        {draftEditing
                                                            ? "Preview"
                                                            : "Edit"}
                                                    </button>
                                                    <button
                                                        onClick={() =>
                                                            setDraftExpanded(
                                                                false,
                                                            )
                                                        }
                                                        className="text-[10px] text-blue-400 hover:text-blue-600 px-1.5 py-0.5"
                                                        title="Collapse"
                                                    >
                                                        ↓
                                                    </button>
                                                    <button
                                                        onClick={() => {
                                                            setDraftVisible(
                                                                false,
                                                            );
                                                            setDraftExpanded(
                                                                false,
                                                            );
                                                            setDraftText("");
                                                            setDraftEditing(
                                                                false,
                                                            );
                                                        }}
                                                        className="text-[10px] text-blue-400 hover:text-blue-600 px-1.5 py-0.5"
                                                        title="Dismiss"
                                                    >
                                                        ✕
                                                    </button>
                                                </div>
                                            </div>
                                            {/* Body */}
                                            <div className="px-3 py-2">
                                                {draftEditing ? (
                                                    <textarea
                                                        value={draftText}
                                                        onChange={(e) =>
                                                            setDraftText(
                                                                e.target.value,
                                                            )
                                                        }
                                                        rows={4}
                                                        className="w-full text-xs text-blue-800 bg-white border border-blue-200 rounded-lg px-2.5 py-2 resize-none focus:outline-none focus:ring-1 focus:ring-blue-400"
                                                        placeholder="Edit the draft…"
                                                    />
                                                ) : (
                                                    <p className="text-xs text-blue-700 whitespace-pre-wrap leading-relaxed">
                                                        {draftText ||
                                                            "Neema has a reply ready."}
                                                    </p>
                                                )}
                                            </div>
                                            {/* Actions */}
                                            <div className="flex items-center gap-2 px-3 pb-2.5">
                                                <Btn
                                                    small
                                                    onClick={approveDraft}
                                                    variant="primary"
                                                >
                                                    ✓ Send
                                                </Btn>
                                                <Btn
                                                    small
                                                    onClick={() => {
                                                        setReplyText(draftText);
                                                        setDraftVisible(false);
                                                        setDraftExpanded(false);
                                                        setDraftText("");
                                                        setDraftEditing(false);
                                                    }}
                                                    variant="secondary"
                                                >
                                                    Edit & send manually
                                                </Btn>
                                                <Btn
                                                    small
                                                    onClick={() => {
                                                        setDraftVisible(false);
                                                        setDraftExpanded(false);
                                                        setDraftText("");
                                                        setDraftEditing(false);
                                                    }}
                                                    variant="ghost"
                                                >
                                                    Dismiss
                                                </Btn>
                                            </div>
                                        </div>
                                    )}

                                    {/* Reply preview — the message we're answering. */}
                                    {quoted && (
                                        <div className="flex items-start gap-2 mb-2 px-3 py-2 rounded-lg bg-[#f1f5f9] border-l-2 border-[#f59e0b]">
                                            <div className="flex-1 min-w-0">
                                                <span className="text-[10px] font-semibold text-[#f59e0b] uppercase tracking-wide">
                                                    {quoted.msgId
                                                        ? `Replying to ${quoted.sender === "user" ? "Customer" : quoted.sender === "ai" ? "Neema" : "you"}`
                                                        : `Replying to ${CHANNEL_CONFIG[quoted.channel as Channel]?.label ?? quoted.channel}`}
                                                </span>
                                                <p className="text-xs text-[#475569] truncate">
                                                    {quoted.text.trim() && quoted.text.trim() !== "[image]"
                                                        ? quoted.text
                                                        : quoted.mediaUrl ? "📷 Photo"
                                                        : quoted.mediaType ? `[${quoted.mediaType}]` : quoted.text}
                                                </p>
                                            </div>
                                            {quoted.mediaUrl && (
                                                <img src={quoted.mediaUrl} alt="quoted"
                                                     className="w-9 h-9 rounded object-cover flex-shrink-0" />
                                            )}
                                            <button
                                                onClick={() => setQuoteDraft(null)}
                                                title="Remove quote"
                                                className="text-[#94a3b8] hover:text-[#475569] text-sm leading-none flex-shrink-0"
                                            >✕</button>
                                        </div>
                                    )}

                                    {/* Messaging-window state — say it BEFORE a reply
                                        is typed that Meta would refuse. */}
                                    {window24 && window24.mode !== "n/a" && (
                                        <WindowStrip win={window24} />
                                    )}

                                    {/* Translate-to-their-language toggle (Samsung-keyboard style):
                                        ON by default when the thread reads foreign; type English,
                                        preview what they'll receive, send in their tongue. */}
                                    {(threadLang || txOn) && (
                                        <div className="mb-2 flex items-center gap-2 flex-wrap">
                                            <button
                                                onClick={() => activeConvId &&
                                                    setTxMode((sMap) => ({ ...sMap, [activeConvId]: !txOn }))}
                                                className={`text-[10px] font-semibold px-2.5 py-1 rounded-full border transition-colors ${
                                                    txOn
                                                        ? "bg-[#e6f3d8] text-[#427425] border-[#427425]/30"
                                                        : "bg-stone-100 text-stone-500 border-stone-200 dark:text-slate-300 dark:border-slate-600"
                                                }`}
                                                title={txOn
                                                    ? "Your English will be sent in the customer's language — click to send English as typed"
                                                    : "Click to translate your reply into the customer's language"}
                                            >
                                                🌐 {txOn
                                                    ? `Sending in ${txPreview?.lang ?? threadLang ?? "their language"}`
                                                    : "Translate: off"}
                                            </button>
                                            {txOn && txBusy && (
                                                <span className="text-[10px] text-stone-400 animate-pulse">translating…</span>
                                            )}
                                        </div>
                                    )}
                                    {txOn && txPreview && replyText.trim().length > 1 && (
                                        <div className="mb-2 px-3 py-2 rounded-xl bg-stone-50 border border-stone-200">
                                            <div className="text-[10px] uppercase tracking-wide text-stone-400 font-semibold mb-0.5">
                                                They will receive{txPreview.lang ? ` — ${txPreview.lang}` : ""}
                                            </div>
                                            <div className="text-xs text-stone-600 italic whitespace-pre-wrap">
                                                {txPreview.text}
                                            </div>
                                        </div>
                                    )}
                                    {/* The composer row: attach · Neema · [text + emoji] · mic/send.
                                        Secondary tools open on demand (owner, 2026-11-09). */}
                                    <div className="relative flex gap-1.5 sm:gap-2 items-end">
                                        <input
                                            ref={fileInputRef}
                                            type="file"
                                            accept={attachAccept ?? ACCEPT_TYPES}
                                            multiple
                                            className="hidden"
                                            onChange={handleFileSelect}
                                        />
                                        {voice.state === "idle" && (
                                            <>
                                                <AttachMenu
                                                    open={attachOpen}
                                                    onToggle={() => { setAttachOpen((o) => !o); setToolsOpen(false); setEmojiOpen(false); }}
                                                    onClose={() => setAttachOpen(false)}
                                                    onPick={openPicker}
                                                    channel={activeConv.channel || "whatsapp"}
                                                />
                                                <ToolsMenu
                                                    open={toolsOpen}
                                                    onToggle={() => { setToolsOpen((o) => !o); setAttachOpen(false); setEmojiOpen(false); }}
                                                    onClose={() => setToolsOpen(false)}
                                                    canDraft={!draftVisible && activeConv.intercept_mode === "human"}
                                                    drafting={generatingDraft}
                                                    onDraft={() => { setToolsOpen(false); generateDraft(); }}
                                                    enterSends={enterSends}
                                                    onEnterSends={setEnterSends}
                                                />
                                            </>
                                        )}
                                        {voice.state !== "idle" ? (
                                            <VoiceBar v={voice} sending={sendingVoice} onSend={sendVoice} />
                                        ) : (
                                        <div className="relative flex-1 min-w-0">
                                        <textarea
                                            ref={composerRef}
                                            value={replyText}
                                            onChange={(e) => {
                                                setReplyText(e.target.value);
                                                // Grow with the message, up to ~5 lines,
                                                // then scroll inside — like WhatsApp.
                                                const t = e.currentTarget;
                                                t.style.height = "auto";
                                                t.style.height = Math.min(t.scrollHeight, 132) + "px";
                                            }}
                                            onKeyDown={(e) => {
                                                // Never mid-composition (an IME / phone keyboard
                                                // finishing a word) — that Enter is the word's.
                                                if (e.nativeEvent.isComposing || e.key !== "Enter") return;
                                                // Enter sends (Shift+Enter = new line), or — when the
                                                // agent switched it off — Ctrl/⌘+Enter sends.
                                                const send = enterSends ? !e.shiftKey : (e.metaKey || e.ctrlKey);
                                                if (!send) return;
                                                e.preventDefault();
                                                (e.currentTarget as HTMLTextAreaElement).style.height = "auto";
                                                sendReply();
                                            }}
                                            placeholder={window24?.mode === "human_agent"
                                                ? "Type a reply — goes out under your name (human agent)…"
                                                : "Type a reply…"}
                                            rows={1}
                                            aria-label="Reply"
                                            data-conversation-id={activeConvId}
                                            // text-[14px] on mobile is load-bearing: any
                                            // input under 16px makes iOS Safari zoom the
                                            // whole page on focus, which is the single
                                            // ugliest thing that happened when typing here.
                                            className="block w-full resize-none pl-4 pr-11 py-2.5 text-[14px] sm:text-[10px] leading-snug rounded-2xl min-h-[44px] max-h-[132px] bg-white border border-[#e5e8e2] text-[#1c2917] dark:bg-slate-800 dark:border-slate-600 dark:text-white shadow-[0_1px_2px_rgba(28,41,23,0.04)] transition-shadow focus:outline-none focus:border-[#f5c46b] focus:ring-4 focus:ring-[#f59e0b]/10 placeholder:text-stone-400"
                                        />
                                        <button
                                            type="button"
                                            onClick={() => { setEmojiOpen((o) => !o); setAttachOpen(false); setToolsOpen(false); }}
                                            title="Emoji"
                                            aria-label="Emoji"
                                            aria-expanded={emojiOpen}
                                            className={`absolute right-1.5 bottom-1.5 h-8 w-8 rounded-xl flex items-center justify-center transition-colors ${emojiOpen ? "bg-[#fef3c7] text-[#b45309]" : "text-[#94a3b8] hover:text-[#64748b] hover:bg-[#f3f5f0]"}`}
                                        >
                                            <svg className="w-[18px] h-[18px]" fill="none" stroke="currentColor" viewBox="0 0 24 24" strokeWidth={1.8}>
                                                <circle cx="12" cy="12" r="9" />
                                                <path strokeLinecap="round" d="M8.5 14.5s1.3 1.8 3.5 1.8 3.5-1.8 3.5-1.8" />
                                                <path strokeLinecap="round" d="M9 9.5h.01M15 9.5h.01" strokeWidth={2.6} />
                                            </svg>
                                        </button>
                                        </div>
                                        )}
                                        {/* Anchored to the whole row, so it never runs off a phone's edge. */}
                                        {emojiOpen && voice.state === "idle" && (
                                            <EmojiPicker onPick={insertEmoji} onClose={() => setEmojiOpen(false)} />
                                        )}
                                        {voice.state === "idle" && (replyText.trim() || !voiceSupported() || (activeConv.channel || "whatsapp") === "sms") ? (
                                        <button
                                            onClick={sendReply}
                                            disabled={
                                                !replyText.trim() || sending ||
                                                window24?.mode === "closed"
                                            }
                                            title={window24?.mode === "closed"
                                                ? (window24.reason || "Outside the messaging window")
                                                : enterSends ? "Send (Enter)" : "Send (Ctrl/⌘ + Enter)"}
                                            aria-label="Send"
                                            className="h-11 w-11 sm:h-10 sm:w-10 rounded-2xl disabled:opacity-40 active:scale-95 flex items-center justify-center text-white transition-all shadow-sm bg-[#f59e0b] hover:bg-[#d97706] disabled:hover:bg-[#f59e0b] flex-shrink-0"
                                        >
                                            {sending ? (
                                                <div className="w-4 h-4 border-2 border-white border-t-transparent rounded-full animate-spin" />
                                            ) : (
                                                <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 19l9 2-9-18-9 18 9-2zm0 0v-8" />
                                                </svg>
                                            )}
                                        </button>
                                        ) : voice.state === "idle" ? (
                                        <button
                                            type="button"
                                            onClick={voice.start}
                                            disabled={window24?.mode === "closed"}
                                            title={window24?.mode === "closed" ? (window24.reason || "Outside the messaging window") : "Record a voice note"}
                                            aria-label="Record a voice note"
                                            className="h-11 w-11 sm:h-10 sm:w-10 rounded-2xl flex items-center justify-center text-[#64748b] bg-[#f1f3f5] hover:bg-[#e5e8eb] active:scale-95 transition-all disabled:opacity-40 flex-shrink-0"
                                        >
                                            <svg className="w-[18px] h-[18px]" fill="none" stroke="currentColor" viewBox="0 0 24 24" strokeWidth={1.9}>
                                                <rect x="9" y="3" width="6" height="11" rx="3" />
                                                <path strokeLinecap="round" d="M5.5 11a6.5 6.5 0 0013 0M12 17.5V21" />
                                            </svg>
                                        </button>
                                        ) : null}
                                    </div>
                                    {voice.state === "idle" && replyText.includes("\n") === false && replyText.trim().length > 0 && (
                                        <p className="hidden sm:block mt-1 px-1 text-[10px] text-stone-400 select-none">
                                            {enterSends ? "Enter to send · Shift + Enter for a new line" : "Ctrl/⌘ + Enter to send · Enter for a new line"}
                                        </p>
                                    )}

                                    {/* Media attachment preview panel (multi-select) */}
                                    {mediaItems.length > 0 && (
                                        <div className="mt-2 p-2.5 rounded-xl space-y-2" style={{ backgroundColor: "#f5f7f2", border: "1px solid #e8ebe3" }}>
                                            {/* Per-file rows — each with its OWN caption (WhatsApp-style) */}
                                            <div className="space-y-2">
                                                {mediaItems.map((it) => (
                                                    <div key={it.id} className="flex items-center gap-2">
                                                        <div className="relative flex-shrink-0">
                                                            {it.previewUrl ? (
                                                                <img
                                                                    src={it.previewUrl}
                                                                    alt={it.file.name}
                                                                    title={it.file.name}
                                                                    className="w-14 h-14 rounded-lg object-cover border border-[#edf0ea]"
                                                                />
                                                            ) : (
                                                                <div className="w-14 h-14 rounded-lg flex flex-col items-center justify-center gap-0.5 px-1" style={{ backgroundColor: "#e8ebe3" }} title={it.file.name}>
                                                                    <svg className="w-5 h-5" style={{ color: "#8a9e80" }} fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                                                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M7 21h10a2 2 0 002-2V9.414a1 1 0 00-.293-.707l-5.414-5.414A1 1 0 0012.586 3H7a2 2 0 00-2 2v14a2 2 0 002 2z" />
                                                                    </svg>
                                                                    <span className="text-[10px] leading-tight text-[#5f6f57] truncate max-w-[52px]">{it.file.name}</span>
                                                                </div>
                                                            )}
                                                            <button
                                                                onClick={() => removeMediaItem(it.id)}
                                                                disabled={uploadingMedia}
                                                                title="Remove"
                                                                className="absolute -top-1.5 -right-1.5 w-5 h-5 rounded-full bg-[#1c2917] text-white text-xs leading-none flex items-center justify-center shadow disabled:opacity-40 hover:bg-black"
                                                            >
                                                                ✕
                                                            </button>
                                                        </div>
                                                        {/* Audio carries no caption on WhatsApp or Meta. */}
                                                        {it.file.type.startsWith("audio/") ? (
                                                            <span className="flex-1 min-w-0 px-2 text-xs text-[#5f6f57] truncate">{it.file.name} · audio, sent without a caption</span>
                                                        ) : (
                                                        <input
                                                            value={it.caption}
                                                            onChange={(e) => updateMediaCaption(it.id, e.target.value)}
                                                            disabled={uploadingMedia}
                                                            placeholder="Add a caption (optional)…"
                                                            className="flex-1 min-w-0 px-2 py-1.5 text-xs rounded-lg focus:outline-none focus:ring-1 focus:ring-[#589b31]"
                                                            style={{ backgroundColor: "#ffffff", border: "1px solid #e8ebe3", color: "#1c2917" }}
                                                        />
                                                        )}
                                                    </div>
                                                ))}
                                                {/* Add-more tile */}
                                                <button
                                                    onClick={() => fileInputRef.current?.click()}
                                                    disabled={uploadingMedia}
                                                    title="Add more"
                                                    className="w-14 h-14 rounded-lg border border-dashed border-[#c7cec0] flex items-center justify-center text-[#8a9e80] hover:bg-[#eef1ea] disabled:opacity-40"
                                                >
                                                    <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 4v16m8-8H4" />
                                                    </svg>
                                                </button>
                                            </div>

                                            <div className="flex items-center gap-1.5">
                                                <button
                                                    onClick={sendMedia}
                                                    disabled={uploadingMedia}
                                                    className="flex items-center gap-1 h-7 px-3 disabled:opacity-50 text-white text-xs font-medium rounded-lg transition-colors"
                                                    style={{ backgroundColor: "#589b31" }}
                                                >
                                                    {uploadingMedia ? (
                                                        <div className="w-3 h-3 border-2 border-white border-t-transparent rounded-full animate-spin" />
                                                    ) : (
                                                        <>
                                                            <svg className="w-3 h-3" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                                                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 19l9 2-9-18-9 18 9-2zm0 0v-8" />
                                                            </svg>
                                                            {mediaItems.length > 1 ? `Send ${mediaItems.length}` : "Send"}
                                                        </>
                                                    )}
                                                </button>
                                                <button
                                                    onClick={clearMediaAttachment}
                                                    disabled={uploadingMedia}
                                                    className="h-7 px-3 text-xs rounded-lg transition-colors disabled:opacity-40"
                                                    style={{ color: "#8a9e80", border: "1px solid #e8ebe3" }}
                                                >
                                                    Cancel
                                                </button>
                                                <span className="ml-auto text-[10px] text-[#8a9e80]">
                                                    Images up to 5 MB each
                                                </span>
                                            </div>
                                        </div>
                                    )}
                                </div>
                            )}

                        {/* Lock banner */}
                        {activeConv.intercept_mode === "human" &&
                        activeConv.assigned_agent_id &&
                        activeConv.assigned_agent_id !== currentAgentId &&
                        !canOverride ? (
                            <div className="px-4 py-4 flex items-center justify-center gap-2" style={{ borderTop: "1px solid #edf0ea", backgroundColor: "#fafbf8" }}>
                                <span className="text-base">🔒</span>
                                <p className="text-xs" style={{ color: "#8a9e80" }}>
                                    Handled by{" "}
                                    <strong style={{ color: "#589b31" }}>
                                        {activeConv.assigned_agent_name ??
                                            "another agent"}
                                    </strong>{" "}
                                    — ask them to release it, or ask the super admin to take it over
                                </p>
                                {canHandleConversations && (() => {
                                    const req = activeConv.handover_request;
                                    if (req && req.from_agent_id === currentAgentId)
                                        return <span className="text-xs ml-2" style={{ color: "#8a9e80" }}>· 🤝 Asked — waiting for their answer</span>;
                                    if (req)
                                        return <span className="text-xs ml-2" style={{ color: "#8a9e80" }}>· 🤝 {req.from_agent_name} has asked already</span>;
                                    return (
                                        <Btn small variant="secondary" disabled={!!convBusy}
                                             onClick={() => askHandover(activeConv.id)}>
                                            {convBusy === "handover" ? <span className="inline-block w-3 h-3 border-2 border-current border-t-transparent rounded-full animate-spin" /> : "🤝"} Ask to hand over
                                        </Btn>
                                    );
                                })()}
                            </div>
                        ) : null}
                        {/* The internal notes dock stays at the bottom of the conversation,
                            opening into the team note, Neema's brief and the history. */}
                        <ThreadNoteDock
                            convId={activeConv.id}
                            notes={threadNotes}
                            editSignal={noteEditSignal}
                            hasNoteShortcut={canHandleConversations}
                            onUseLine={activeConv.intercept_mode === "human" &&
                                (activeConv.assigned_agent_id === currentAgentId || adminHere)
                                ? (t) => setReplyText(t) : undefined}
                        />
                        </div>
                    </>
                )}
            </div>
            {activeConv && !noChat && !profileDrawer && (
                <aside className={`${sunrise.focus} ${sunrise.profileColumn}`} aria-label="Contact workspace"
                    data-review-workspace={desktopPayments || desktopPreviewQueue || undefined}>
                    <ContactWorkspaceHeading context="Inbox"/>
                    <CustomerSidebar key={JSON.stringify([activeConv.id, activeConv.person_id,currentAgentId,canSeePayments])} canSeeOrders={canSeePayments}
                        conversation={activeConv}
                        orders={orders}
                        onToast={onToast}
                        className="min-h-0 flex flex-1 flex-col overflow-hidden"
                        nameClassName={sunrise.profileName}
                        hideHeader
                        pinSummary
                        workspace={activityWorkspace}
                        hideNeemaTools
                        onOpenIdentity={openIdentityConversation}
                        onPrefillReply={putInComposer}
                        onSummary={canSeePayments ? onPanelFacts : undefined}
                        onFactsChange={refetchConversations}
                        onNameChange={(contact, newName) => {
                            setConversations((prev) =>
                                prev.map((c) =>
                                    (c.wa_id || c.external_id) === contact
                                        ? {
                                              ...c,
                                              name: newName,
                                              contact_name: newName,
                                          }
                                        : c,
                                ),
                            );
                        }}
                    />
                </aside>
            )}
        </div>
    );

    const NoteModalEl = (
        <Modal
            show={noteModal}
            onClose={() => setNoteModal(false)}
            title="Add Note"
        >
            <TextareaField
                label="Note"
                value={noteText}
                onChange={(v) => setNoteText(v)}
                placeholder="Internal note (not sent to customer)…"
                rows={4}
            />
            <div className="flex gap-2">
                <Btn
                    onClick={async () => {
                        if (!noteText.trim() || !activeConvId) return;
                        const text = noteText.trim();
                        try {
                            const optimistic: Message = {
                                id: `optimistic-note-${Date.now()}`,
                                direction: "outbound",
                                sender: "human_agent",
                                text,
                                isNote: true,
                                created_at: new Date().toISOString(),
                            };
                            setMessages((m) => ({
                                ...m,
                                [activeConvId]: [
                                    ...(m[activeConvId] ?? []),
                                    optimistic,
                                ],
                            }));
                            setNoteModal(false);
                            setNoteText("");
                            onToast("Note saved");

                            await conversationsApi.addNote(activeConvId, text);
                            const epoch = epochOf(activeConvId);
                            const msgs =
                                await conversationsApi.messages(activeConvId);
                            if (epoch === epochOf(activeConvId)) setMessages((m) => ({
                                ...m,
                                [activeConvId]: msgs,
                            }));
                        } catch {
                            setMessages((m) => ({
                                ...m,
                                [activeConvId]: (m[activeConvId] ?? []).filter(
                                    (msg) =>
                                        !msg.id?.startsWith("optimistic-note-"),
                                ),
                            }));
                            setNoteText(text);
                            setNoteModal(true);
                            onToast("Failed to save note", "error");
                        }
                    }}
                    variant="primary"
                >
                    Save Note
                </Btn>
                <Btn onClick={() => setNoteModal(false)} variant="outline">
                    Cancel
                </Btn>
            </div>
        </Modal>
    );

    const clearHistory = async () => {
        if (!activeConvId) return;
        setClearing(true);
        try {
            await conversationsApi.clearHistory(activeConvId);
            historyCleared(activeConvId);
            setClearConfirm(false);
            refetchConversations?.();
            onToast("Chat history cleared");
        } catch (err: any) {
            onToast(
                err?.message?.includes("403")
                    ? "You don't have permission to clear chat history"
                    : "Failed to clear history",
                "error",
            );
        } finally {
            setClearing(false);
        }
    };

    const ClearHistoryModalEl = (
        <Modal
            show={clearConfirm}
            onClose={() => setClearConfirm(false)}
            title="Clear Chat History"
        >
            <p className="text-[10px] text-stone-600 mb-4">
                This will permanently delete all messages in this conversation.
                The conversation record and customer profile will be kept. This
                cannot be undone.
            </p>
            <div className="flex gap-2">
                <Btn
                    onClick={clearHistory}
                    variant="danger"
                    disabled={clearing}
                >
                    {clearing ? "Clearing…" : "Yes, clear history"}
                </Btn>
                <Btn onClick={() => setClearConfirm(false)} variant="outline">
                    Cancel
                </Btn>
            </div>
        </Modal>
    );

    const NeemaToolModal = neemaTool?.id === activeConv?.id && neemaTool && (
        <Modal show onClose={() => setNeemaTool(undefined)}
            title={neemaTool.mode === "ask" ? "Ask Neema" : "Neema team answer"}>
            {neemaTool.mode === "ask" ? <AskNeemaBox conversationId={neemaTool.id}/>
                : <AnswerViaNeemaBox conversationId={neemaTool.id}/>}
        </Modal>
    );

    const profilePanel = profileDrawer && mobileCrmOpen && activeConv && !noChat && (
        <ContactWorkspaceDrawer key={activeConv.id} activeTab={workspaceTab} close={() => setMobileCrmOpen(false)}>
            <CustomerSidebar key={JSON.stringify([activeConv.id, activeConv.person_id,currentAgentId,canSeePayments])} canSeeOrders={canSeePayments}
                conversation={activeConv}
                orders={orders}
                onToast={onToast}
                onClose={() => setMobileCrmOpen(false)}
                onOpenIdentity={openIdentityConversation}
                onPrefillReply={putInComposer}
                className="w-full"
                nameClassName={sunrise.profileName}
                hideHeader
                compactWorkspace
                workspace={activityWorkspace}
                hideNeemaTools
                onFactsChange={refetchConversations}
                onNameChange={(contact, newName) => {
                    setConversations((prev) =>
                        prev.map((c) =>
                            (c.wa_id || c.external_id) === contact
                                ? {
                                      ...c,
                                      name: newName,
                                      contact_name: newName,
                                  }
                                : c,
                        ),
                    );
                }}
            />
        </ContactWorkspaceDrawer>
    );

    if (isMobile) {
        return (
            <div className="flex-1 overflow-hidden flex flex-col">
                <div
                    className="flex flex-col flex-1 overflow-hidden"
                    style={{ paddingBottom: phone && mobilePanel === "list" ? undefined : "env(safe-area-inset-bottom)" }}
                >
                    {mobilePanel === "list" ? (
                        ConvList
                    ) : (
                        <div className={`flex flex-col flex-1 overflow-hidden ${phone ? "pb-16" : ""}`}>

                            <InboxHealth inbox={inbox}/>
                            {ThreadPanel}
                        </div>
                    )}
                </div>
                {InboxReviewEl}
                {TransferModalEl}
                {NoteModalEl}
                {ClearHistoryModalEl}
                {NeemaToolModal}

                {profilePanel}
            </div>
        );
    }

    return (
        <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
            {!contactReview && desktopSearchTarget && createPortal(
                <InboxSearch pinned payments={paymentView} value={paymentView ? paymentSearch : searchQ}
                    change={paymentView ? setPaymentSearch : setSearchQ}/>,
                desktopSearchTarget,
            )}
            <div className="flex min-h-0 flex-1 overflow-hidden">
                {ConvList}
                {contactReview ? <div className={sunrise.contactQueuePane + " " + sunrise.inbox}>
                    {contactQueuePanel}
                </div> : ThreadPanel}
            </div>
            {InboxReviewEl}
            {TransferModalEl}
            {NoteModalEl}
            {ClearHistoryModalEl}
            {NeemaToolModal}
            {profilePanel}

            {/* {typeof window !== "undefined" && (
                <div
                    style={{
                        background: "red",
                        color: "white",
                        fontSize: 10,
                        padding: "4px 8px",
                        position: "fixed",
                        bottom: 0,
                        left: 0,
                        zIndex: 9999,
                        maxWidth: "100vw",
                        wordBreak: "break-all",
                    }}
                >
                    id={currentAgentId ?? "none"} | role={currentRole ?? "none"}{" "}
                    | super={String(isSuperuser)} | canHandle=
                    {String(canHandleConversations)} | agent=
                    {JSON.stringify(currentAgent)} | me=
                    {(() => {
                        profileApi
                            .me()
                            .then((data) =>
                                console.log("profileApi.me():", data),
                            )
                            .catch((e) =>
                                console.error("profileApi.me() error:", e),
                            );
                        return "check console";
                    })()}
                </div>
            )} */}
            {albumViewer && (
                <AlbumViewer
                    items={albumViewer.items}
                    start={albumViewer.start}
                    onClose={() => setAlbumViewer(null)}
                />
            )}
        </div>
    );
}
