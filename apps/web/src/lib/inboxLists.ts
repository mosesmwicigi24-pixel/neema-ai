/**
 * The inbox list's memory and its read gate — the parts of useInbox that have
 * no React in them, so they can be tested on their own.
 *
 * Owner, 2026-12-12: every channel filter cleared the list to a spinner for
 * about a second, including a filter looked at a moment before.
 */

/** What the server last returned for one exact set of filters. */
export interface RememberedList {
    ids: string[];
    cursor: string | null;
    /** Server pages loaded for these filters. */
    pages: number;
    /** Rows a deep link added to this list. */
    revealed: string[];
}

/** Lists by exact filter key, for ONE signed-in agent. Another agent signing
 *  in on the same browser starts with nothing of the previous one's. */
export class ListMemory {
    private agent: string | null = null;
    private lists = new Map<string, RememberedList>();

    /** Call with the signed-in agent before any read or write. */
    use(agent: string | null) {
        if (agent === this.agent) return;
        this.agent = agent;
        this.lists.clear();
    }
    get(key: string): RememberedList | null {
        return this.agent ? this.lists.get(key) ?? null : null;
    }
    set(key: string, list: RememberedList) {
        if (this.agent) this.lists.set(key, list);
    }
}

/** What the list pane may claim. "cold": nothing known for these filters yet,
 *  a read is on its way. "empty": the SERVER answered with no rows. */
export type ListState = "cold" | "ready" | "empty";

export function listStateOf(rows: number, serverAnswered: boolean): ListState {
    return rows > 0 ? "ready" : serverAnswered ? "empty" : "cold";
}

/** The rows of one channel among a list already read for every channel. */
export function rowsOfChannel(ids: string[], channel: string | undefined, channelOf: (id: string) => string): string[] {
    return channel && channel !== "all" ? ids.filter((id) => channelOf(id) === channel) : [];
}

export interface Ticket { seq: number; key: string; signal: AbortSignal }

/**
 * One first-page read at a time.
 *
 * A read for the SAME filters as the one in flight is not started: it is
 * noted, and `end` says to run once more (the poll, a push event and a tab
 * focus landing together become one read and one follow-up, not three).
 * A read for DIFFERENT filters cancels the one in flight.
 */
export class ReadGate {
    private seq = 0;
    private cur: { seq: number; key: string; ctrl: AbortController; again: boolean } | null = null;

    begin(key: string): Ticket | null {
        if (this.cur && this.cur.key === key) {
            this.cur.again = true;
            return null;
        }
        this.cur?.ctrl.abort();
        const ctrl = new AbortController();
        this.cur = { seq: ++this.seq, key, ctrl, again: false };
        return { seq: this.cur.seq, key, signal: ctrl.signal };
    }
    /** Is this still the read whose answer counts? */
    current(t: Ticket): boolean {
        return this.cur?.seq === t.seq;
    }
    /** The read settled. True when another read for the same filters was
     *  asked for meanwhile and should run now. A superseded read ends false. */
    end(t: Ticket): boolean {
        if (this.cur?.seq !== t.seq) return false;
        const again = this.cur.again;
        this.cur = null;
        return again;
    }
    cancel() {
        this.cur?.ctrl.abort();
        this.cur = null;
    }
}

/** One cancellable read per key (a thread's first page, a profile): starting
 *  a new one cancels the last, and only the newest may write its result. */
export class LatestRead {
    private seq = 0;
    private ctrl: AbortController | null = null;

    start(): { seq: number; signal: AbortSignal } {
        this.ctrl?.abort();
        this.ctrl = new AbortController();
        return { seq: ++this.seq, signal: this.ctrl.signal };
    }
    isLatest(seq: number): boolean {
        return seq === this.seq;
    }
    cancel() {
        this.ctrl?.abort();
        this.ctrl = null;
        this.seq++;
    }
}

/** A count per thread that a cleared history raises. A read notes it before
 *  its request and checks it on return: a different count means the answer
 *  is a snapshot from before the clear and must not be put on screen. */
export class ThreadEpochs {
    private n = new Map<string, number>();
    of(id: string): number { return this.n.get(id) ?? 0; }
    bump(id: string) { this.n.set(id, this.of(id) + 1); }
}
