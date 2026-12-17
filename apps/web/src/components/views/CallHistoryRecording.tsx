"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";
import { apiErrorDetail, callsApi, type ApiCall, type CallTranscriptResp } from "@/lib/api";
import { fmtDuration, mediaSrc } from "@/lib/callCard";
import { callStatus, speakerTurns } from "@/lib/callStatus";
import { HistoryIcon } from "./CallHistoryIcon";
import s from "./ConversationCallHistory.module.css";

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000/api";
const BARS = [8, 12, 16, 9, 22, 28, 19, 10, 17, 25, 31, 18, 9, 15, 23, 29, 25, 17, 10, 14, 27, 20, 32,
    24, 13, 12, 17, 22, 29, 17, 12, 9, 17, 24, 20, 14, 9];
const playbackTime = (seconds: number) => fmtDuration(seconds) ?? "0:00";

export function CallHistoryRecording({ call, callLabel, onReview, onBack }: {
    call: ApiCall; callLabel: string; onReview?: () => Promise<void>; onBack: () => void;
}) {
    const descriptionId = useId();
    const audio = useRef<HTMLAudioElement>(null);
    const playerDialog = useRef<HTMLDialogElement>(null);
    const pending = useRef(false);
    const lastRecordingFlag = useRef(call.has_recording);
    const [detail, setDetail] = useState<CallTranscriptResp | null>(null);
    const [loading, setLoading] = useState(false);
    const [lookupFailed, setLookupFailed] = useState(false);
    const reviewing = useRef(false);
    const [savingReview, setSavingReview] = useState(false);
    const [reviewError, setReviewError] = useState("");
    const [error, setError] = useState("");
    const [playerError, setPlayerError] = useState("");
    const [sourceReady, setSourceReady] = useState(false);
    const [playback, setPlayback] = useState<"ready" | "playing" | "paused" | "finished">("ready");
    const [time, setTime] = useState(0);
    const [length, setLength] = useState(call.duration ?? 0);
    const [showWords, setShowWords] = useState(false);
    const [starting, setStarting] = useState(false);
    const status = callStatus(call);
    const summaryPending = ["processing", "queued", "pending"].includes(call.transcript_state ?? call.transcript_status ?? "");
    const hasRecording = detail?.has_recording ?? !!call.has_recording;
    const finishedCall = !call.audio_failed && ["completed", "ended"].includes(call.status);
    const checkForRecording = finishedCall && !call.has_recording;
    const transcriptionAllowed = hasRecording && !call.has_transcript && !summaryPending &&
        call.transcript_state !== "done" && call.transcript_status !== "done";

    useEffect(() => {
        const element = audio.current;
        return () => { element?.pause(); };
    }, [hasRecording]);

    const load = useCallback(async () => {
        pending.current = true;
        setLoading(true);
        try {
            const next = await callsApi.transcript(call.call_id);
            if (next.call_id !== call.call_id) throw new Error("Recording returned for a different call.");
            setDetail(next);
            setLookupFailed(false);
            return next;
        } finally {
            pending.current = false;
            setLoading(false);
        }
    }, [call.call_id]);

    const checkRecording = useCallback(async () => {
        try {
            await load();
        } catch {
            setLookupFailed(true);
        }
    }, [load]);

    useEffect(() => {
        const recordingChanged = lastRecordingFlag.current !== call.has_recording;
        lastRecordingFlag.current = call.has_recording;
        if (checkForRecording || recordingChanged) void checkRecording();
    }, [call.has_recording, checkForRecording, checkRecording]);

    async function markReviewed() {
        if (!onReview || reviewing.current || playback !== "finished") return;
        reviewing.current = true;
        setSavingReview(true);
        setReviewError("");
        try {
            await onReview();
        } catch (e) {
            setReviewError(apiErrorDetail(e) || "Couldn’t mark the call reviewed. Try again.");
        } finally {
            reviewing.current = false;
            setSavingReview(false);
        }
    }

    async function preparePlayer() {
        const element = audio.current;
        if (!element || pending.current) return;
        setPlayerError("");
        setSourceReady(false);
        try {
            const next = await load();
            if (audio.current !== element || !playerDialog.current?.open) return;
            const src = mediaSrc(next.recording_url, API_BASE);
            if (!next.has_recording || !src) {
                setPlayerError("No playable recording was found for this call.");
                return;
            }
            element.src = src;
            setSourceReady(true);
        } catch {
            setPlayerError("Couldn’t load the recording. Try again.");
        }
    }

    async function play() {
        const element = audio.current;
        if (!element || pending.current) return;
        if (!element.paused) { element.pause(); return; }
        if (!sourceReady || element.error) { await preparePlayer(); return; }
        setPlayerError("");
        if (element.ended) element.currentTime = 0;
        try {
            // Safari needs play() to run within the button's user gesture.
            await element.play();
        } catch {
            setPlayerError("Couldn’t play the recording. Try again.");
        }
    }

    async function transcript() {
        if (pending.current) return;
        if (showWords) { setShowWords(false); return; }
        setError("");
        try {
            if (!detail?.transcript) await load();
            setShowWords(true);
        } catch {
            setError("Couldn’t load the transcript. Try again.");
        }
    }

    async function startTranscript() {
        if (starting) return;
        setStarting(true);
        setError("");
        try {
            await callsApi.transcribe(call.call_id);
            await load();
        } catch {
            setError("Couldn’t start transcription. Try again.");
        } finally { setStarting(false); }
    }

    const playerLabel = !sourceReady && playerError ? "Retry recording" : playback === "playing" ? "Pause recording" : playback === "paused" ? "Resume recording"
        : playback === "finished" ? "Replay recording" : "Play recording";
    const playerState = { ready: "Ready", playing: "Playing", paused: "Paused", finished: "Finished" }[playback];
    function closePlayer() {
        if (reviewing.current) return;
        audio.current?.pause();
        playerDialog.current?.close();
    }
    const words = showWords ? detail?.transcript : null;
    const turns = speakerTurns(words);

    return <section className={s.card} aria-label="Call recording">
        <div className={s.recordingTitle}><h3>Call recording</h3>{length > 0 && <small>Duration {playbackTime(length)}</small>}</div>
        {hasRecording ? <>
            <button type="button" className={s.openPlayer} onClick={() => {
                playerDialog.current?.showModal();
                if (!sourceReady || audio.current?.error) void preparePlayer();
            }}>
                Open recording player
            </button>
            <dialog ref={playerDialog} className={s.playerDialog} aria-label="Recording player" aria-describedby={descriptionId}
                onCancel={event => { event.preventDefault(); closePlayer(); }}
                onKeyDown={event => { if (event.key === "Escape") event.stopPropagation(); }}>
                <div className={s.recordingTitle}>
                    <div><h2 aria-live="polite">{playerState}</h2><p id={descriptionId}>{callLabel} · Recording</p></div>
                    {call.reviewed_at && <span className={s.badge} data-tone="ready">Reviewed</span>}
                </div>
                <section className={s.card}>
                    <div className={s.recordingTitle}><h3>Call recording</h3>{length > 0 && <small>Duration {playbackTime(length)}</small>}</div>
                    <div className={s.player}>
                        <audio ref={audio} preload="none"
                            onLoadedMetadata={event => {
                                if (Number.isFinite(event.currentTarget.duration)) setLength(event.currentTarget.duration);
                            }}
                            onTimeUpdate={event => setTime(event.currentTarget.currentTime)}
                            onPlaying={() => setPlayback("playing")}
                            onPause={event => { if (!event.currentTarget.ended) setPlayback("paused"); }}
                            onEnded={event => { setTime(event.currentTarget.currentTime); setPlayback("finished"); }}
                            onError={() => {
                                setSourceReady(false);
                                setPlayerError("Couldn’t play the recording. Try again.");
                            }}/>
                        <button className={s.playerButton} type="button" onClick={() => void play()} disabled={loading || savingReview}>
                            <span><HistoryIcon name={playback === "playing" ? "pause" : playback === "finished" ? "replay" : "play"}/></span>
                            <span>{playerLabel}<small>{loading ? "Loading…" : { ready: "Ready to play", playing: "Playing recording",
                                paused: "Paused", finished: "Playback complete" }[playback]}</small></span>
                        </button>
                        <div className={s.wave}>
                            <div aria-hidden>{BARS.map((height, i) => <i key={i} style={{ height }} data-elapsed={length > 0 && i / BARS.length < time / length}/>)}</div>
                            <input type="range" min={0} max={length || 1} value={Math.min(time, length)} step="any" aria-label="Recording position"
                                aria-valuetext={playbackTime(time)} disabled={savingReview || playback === "ready" || length <= 0}
                                onChange={event => {
                                    const element = audio.current;
                                    if (element && Number.isFinite(element.duration)) {
                                        element.currentTime = Number(event.currentTarget.value);
                                        if (playback === "finished") setPlayback("paused");
                                    }
                                }}/>
                        </div>
                        <div className={s.playerTime}><span>{playbackTime(time)}</span><span>{playbackTime(length)}</span></div>
                    </div>
                </section>
                {playback === "finished" && onReview ? <div className={s.reviewActions}>
                    <button type="button" className={s.action} data-tone="ready" disabled={savingReview} onClick={() => void markReviewed()}>
                        {savingReview ? "Saving review…" : "Mark as reviewed"}
                    </button>
                    <small>Saves the review and returns to where you opened the call.</small>
                    <button type="button" className={s.action} disabled={savingReview} onClick={() => {
                        closePlayer();
                        onBack();
                    }}>Back without marking</button>
                    {reviewError && <p role="alert">{reviewError}</p>}
                </div> : <button type="button" className={s.action} onClick={closePlayer}>Done</button>}
                {playerError && <p role="alert">{playerError}</p>}
            </dialog>
        </> : checkForRecording && !detail && !lookupFailed ? <p role="status">Checking for a recording…</p>
        : lookupFailed ? <div className={s.unavailable}><p role="status">Couldn’t check for a recording.</p>
            <button type="button" className={s.action} onClick={() => void checkRecording()} disabled={loading}>Retry</button>
        </div> : <div className={s.unavailable}>
            <span><HistoryIcon name="figma-emptyPlay"/></span>
            <div><strong>No recording available</strong><p>{call.status === "missed" || call.status === "callback"
                ? "Missed calls don’t have a recording to play."
                : call.audio_failed || ["failed", "no_answer", "rejected", "cancelled", "declined"].includes(call.status)
                    ? "No recording was captured because the call didn’t connect."
                    : status.live ? "The call is still in progress." : "No recording was attached to this call."}</p>
                {finishedCall && <button type="button" className={s.action} disabled={loading}
                    onClick={() => void checkRecording()}>{loading ? "Checking…" : "Check again"}</button>}
            </div>
        </div>}
        {error && <p role="alert">{error}</p>}
        {(call.has_transcript || detail?.transcript) && <button type="button" className={s.action}
            aria-expanded={showWords} disabled={loading} onClick={() => void transcript()}>
            {showWords ? "Hide transcript" : "Show full transcript"}
        </button>}
        {transcriptionAllowed && !detail?.transcript && detail?.state !== "queued" && detail?.state !== "processing" && detail?.state !== "done" && <button type="button" className={s.action} disabled={starting}
            onClick={() => void startTranscript()}>{starting ? "Starting transcription…" : "Transcribe recording"}</button>}
        {(summaryPending || detail?.state === "queued" || detail?.state === "processing") && <small>Transcription in progress…</small>}
        {showWords && (turns ? <ol className={s.transcript}>{turns.map((turn, i) => <li key={i}><strong>{turn.who}</strong><p>{turn.text}</p></li>)}</ol>
            : <p className={s.transcript}>{words || "No transcript is available for this call."}</p>)}
    </section>;
}
