import type { ApiCall } from "@/lib/api";

type Callback = { original: ApiCall; attempt: ApiCall; answered: boolean };

/** Relate recent attempts only when the recorded channel, handle and outcome agree. */
export function callBackHistory(rows: ApiCall[]): Map<string, Callback> {
    const callbacks = new Map<string, Callback>();
    const missed = new Map<string, { row: ApiCall; timestamp: number }>();
    const ordered = rows
        .map(row => ({ row, timestamp: Date.parse(row.started_at ?? "") }))
        .filter(({ timestamp }) => Number.isFinite(timestamp))
        .sort((a, b) => a.timestamp - b.timestamp);

    for (const { row, timestamp } of ordered) {
        const channel = row.channel || "whatsapp";
        const handle = channel === "messenger" ? row.external_id : row.wa_id || row.external_id;
        if (!handle) continue;
        const key = `${channel}:${handle}`;
        if (row.status === "missed" || row.status === "callback") {
            if (row.follow_up_done_at) missed.delete(key);
            else missed.set(key, { row, timestamp });
            continue;
        }

        const previous = missed.get(key);
        if (!previous || timestamp <= previous.timestamp) continue;
        const original = previous.row;
        const connected = !row.audio_failed && (row.status === "answered" || row.status === "completed" || row.status === "ended");
        const answered = row.status !== "answered" && connected && Boolean(row.answered_at || (row.duration ?? 0) > 0);
        if (row.direction === "outbound" && answered && original.follow_up_open === false) {
            const callback = { original, attempt: row, answered: true };
            callbacks.set(original.call_id, callback);
            callbacks.set(row.call_id, callback);
        } else if (row.direction === "outbound" && (row.audio_failed || row.status === "no_answer" || row.status === "failed")
            && original.follow_up_open) {
            callbacks.set(original.call_id, { original, attempt: row, answered: false });
        }
        if (connected) missed.delete(key);
    }
    return callbacks;
}
