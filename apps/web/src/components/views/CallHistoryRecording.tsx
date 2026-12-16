"use client";

import { useEffect, useRef, useState } from "react";
import { callsApi, type ApiCall, type CallTranscriptResp } from "@/lib/api";
import { fmtDuration, mediaSrc } from "@/lib/callCard";
import { callStatus, speakerTurns } from "@/lib/callStatus";
import { HistoryIcon } from "./CallHistoryIcon";
import s from "./ConversationCallHistory.module.css";

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000/api";
const BARS = [10, 12, 16, 9, 19, 24, 15, 10, 17, 22, 30, 15, 10, 14, 22, 29, 24, 16, 11, 15, 25, 20, 30,
    23, 15, 9, 13, 18, 24, 29, 17, 12, 9, 17, 24, 20, 14, 9];
const playbackTime = (seconds: number) => fmtDuration(seconds) ?? "0:00";

export function CallHistoryRecording({ call }: { call: ApiCall }) {
    const audio = useRef<HTMLAudioElement>(null);
    const pending = useRef(false);
    const [detail, setDetail] = useState<CallTranscriptResp | null>(null);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState("");
    const [playback, setPlayback] = useState<"ready" | "playing" | "paused" | "finished">("ready");
    const [time, setTime] = useState(0);
    const [length, setLength] = useState(call.duration ?? 0);
    const [showWords, setShowWords] = useState(false);
    const [starting, setStarting] = useState(false);
    const status = callStatus(call);
    const summaryPending = ["processing", "queued", "pending"].includes(call.transcript_state ?? call.transcript_status ?? "");
    const transcriptionAllowed = call.has_recording && !call.has_transcript && !summaryPending &&
        call.transcript_state !== "done" && call.transcript_status !== "done";

    useEffect(() => {
        const element = audio.current;
        return () => { element?.pause(); };
    }, [call.has_recording]);

    async function load() {
        pending.current = true;
        setLoading(true);
        try {
            const next = await callsApi.transcript(call.call_id);
            setDetail(next);
            return next;
        } finally {
            pending.current = false;
            setLoading(false);
        }
    }

    async function play() {
        const element = audio.current;
        if (!element || pending.current) return;
        if (!element.paused) { element.pause(); return; }
        setError("");
        try {
            if (!element.getAttribute("src") || element.error) {
                const current = await load();
                if (audio.current !== element) return;
                const src = mediaSrc(current.recording_url, API_BASE);
                if (!src) { setError("No recording was saved for this call."); return; }
                element.src = src;
            }
            if (element.ended) element.currentTime = 0;
            await element.play();
        } catch {
            setError("Couldn’t play the recording. Try again.");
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

    const playerLabel = playback === "playing" ? "Pause recording" : playback === "paused" ? "Resume recording"
        : playback === "finished" ? "Replay recording" : "Play recording";
    const words = showWords ? detail?.transcript : null;
    const turns = speakerTurns(words);

    return <section className={s.card} aria-label="Call recording">
        <div className={s.recordingTitle}><h3>Call recording</h3>{length > 0 && <small>Duration {playbackTime(length)}</small>}</div>
        {call.has_recording ? <div className={s.player}>
            <audio ref={audio} preload="none"
                onLoadedMetadata={event => {
                    if (Number.isFinite(event.currentTarget.duration)) setLength(event.currentTarget.duration);
                }}
                onTimeUpdate={event => setTime(event.currentTarget.currentTime)}
                onPlaying={() => setPlayback("playing")}
                onPause={event => { if (!event.currentTarget.ended) setPlayback("paused"); }}
                onEnded={() => setPlayback("finished")}
                onError={() => setError("Couldn’t play the recording. Try again.")}/>
            <button className={s.playerButton} type="button" onClick={() => void play()} disabled={loading}>
                <span><HistoryIcon name={playback === "playing" ? "pause" : playback === "finished" ? "replay" : "play"}/></span>
                <span>{playerLabel}<small>{loading ? "Loading…" : { ready: "Ready to play", playing: "Playing recording",
                    paused: "Paused", finished: "Playback complete" }[playback]}</small></span>
            </button>
            <div className={s.wave}>
                <div aria-hidden>{BARS.map((height, i) => <i key={i} style={{ height }} data-elapsed={length > 0 && i / BARS.length < time / length}/>)}</div>
                <input type="range" min={0} max={length || 1} value={Math.min(time, length)} step="any" aria-label="Recording position"
                    aria-valuetext={playbackTime(time)} disabled={playback === "ready" || length <= 0}
                    onChange={event => {
                        const element = audio.current;
                        if (element && Number.isFinite(element.duration)) {
                            element.currentTime = Number(event.currentTarget.value);
                            if (playback === "finished") setPlayback("paused");
                        }
                    }}/>
            </div>
            <div className={s.playerTime}><span>{playbackTime(time)}</span><span>{playbackTime(length)}</span></div>
        </div> : <div className={s.unavailable}>
            <span><HistoryIcon name="emptyPlay"/></span>
            <div><strong>No recording available</strong><p>{call.status === "missed" || call.status === "callback"
                ? "Missed calls don’t have a recording to play."
                : call.audio_failed || ["failed", "no_answer", "rejected", "cancelled", "declined"].includes(call.status)
                    ? "No recording was captured because the call didn’t connect."
                    : status.live ? "The call is still in progress." : "No recording was attached to this call."}</p></div>
        </div>}
        {error && <p role="alert">{error}</p>}
        {(call.has_transcript || detail?.transcript) && <button type="button" className={s.action}
            aria-expanded={showWords} disabled={loading} onClick={() => void transcript()}>
            {showWords ? "Hide transcript" : "Show full transcript"}
        </button>}
        {transcriptionAllowed && !detail && <button type="button" className={s.action} disabled={starting}
            onClick={() => void startTranscript()}>{starting ? "Starting transcription…" : "Transcribe recording"}</button>}
        {(summaryPending || detail?.state === "queued" || detail?.state === "processing") && <small>Transcription in progress…</small>}
        {showWords && (turns ? <ol className={s.transcript}>{turns.map((turn, i) => <li key={i}><strong>{turn.who}</strong><p>{turn.text}</p></li>)}</ol>
            : <p className={s.transcript}>{words || "No transcript is available for this call."}</p>)}
    </section>;
}
