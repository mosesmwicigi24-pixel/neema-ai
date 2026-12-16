import Image from "next/image";

const SIZE = {
    back: 18,
    callback: 16,
    chatChevron: 17,
    check: 13,
    chevron: 15,
    emptyPlay: 16,
    emptySummary: 19,
    failed: 17,
    "figma-detailBack": 20,
    "figma-detailIncoming": 19,
    "figma-emptyPlay": 17,
    "figma-layers": 17,
    "figma-next": 16,
    "figma-outgoing": 17,
    history: 19,
    incoming: 17,
    incomingAttention: 19,
    incomingNeutral: 19,
    info: 15,
    layers: 17,
    missed: 17,
    next: 16,
    outgoing: 17,
    pause: 20,
    phone: 16,
    play: 20,
    replay: 20,
    reply: 16,
    storyArrow: 15,
    storyChevron: 14,
    summary: 19,
} as const;

export type CallHistoryIconName = keyof typeof SIZE;

export function HistoryIcon({ name }: { name: CallHistoryIconName }) {
    return <Image unoptimized src={`/call-history/${name}.svg`} alt="" width={SIZE[name]} height={SIZE[name]} aria-hidden />;
}
