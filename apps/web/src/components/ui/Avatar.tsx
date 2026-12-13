import React from "react";
import { initials } from "@/lib/utils";

// Stable, non-photographic placeholders. No name or handle goes to an avatar service.
const PORTRAITS = [
    ["#e1f4eb", "#b5dfce", "#398471"],
    ["#fef0da", "#ffd799", "#b56b22"],
    ["#e3eeff", "#c1d9fa", "#5078b4"],
    ["#eee9fc", "#d7c9f6", "#8063b5"],
    ["#fbe9ec", "#f3c8d0", "#bb6078"],
    ["#e3f4f6", "#bce1e8", "#328294"],
];

function CustomerPlaceholder({ seed }: { seed: string }) {
    let hash = 0;
    for (const char of seed) hash = (Math.imul(31, hash) + char.charCodeAt(0)) >>> 0;
    const [sky, base, ink] = PORTRAITS[hash % PORTRAITS.length];
    return <svg viewBox="0 0 40 40" width="100%" height="100%" aria-hidden="true"
        data-avatar="placeholder" style={{background: `linear-gradient(150deg, ${sky}, ${base})`}}>
        <circle cx="20" cy="15" r="7" fill={ink}/>
        <path d="M5 40c0-9.3 6.7-15 15-15s15 5.7 15 15Z" fill={ink}/>
    </svg>;
}

// Single neutral avatar colour aligned with the UI theme.
// Light stone-green background with dark green initials — visible against
// both the default white list background and the selected-row highlight
// (#f3f9ec) because the tint and border keep it distinct in both states.
const AVATAR_BG     = "rgb(245, 246, 243)";
const AVATAR_TEXT   = "#3a5c28";
const AVATAR_BORDER = "1px solid #dde8d5";

const SIZE_PX: Record<string, number> = {
    xs: 24, sm: 32, md: 40, lg: 48, xl: 64,
};

interface AvatarProps {
    name?: string;
    // Only customer surfaces opt into illustrated fallbacks. Staff retain initials.
    customerKey?: string;
    src?: string | null;
    size?: "xs" | "sm" | "md" | "lg" | "xl" | number;
    className?: string;
}

export function Avatar({
    name,
    customerKey,
    src,
    size = "md",
    className = "",
}: AvatarProps): React.ReactElement {
    const px = typeof size === "number" ? size : (SIZE_PX[size] ?? 40);
    // Key the image itself as well. A previous customer's pixels must never
    // stay on screen while the next image downloads or fails.
    const [failedSrc, setFailedSrc] = React.useState<string | null>(null);
    const showImg = !!src && src !== failedSrc;

    return (
        <div
            style={{
                width:           px,
                height:          px,
                fontSize:        px * 0.36,
                backgroundColor: AVATAR_BG,
                color:           AVATAR_TEXT,
                border:          AVATAR_BORDER,
                fontWeight:      700,
                letterSpacing:   "0.02em",
                flexShrink:      0,
            }}
            className={`rounded-full flex items-center justify-center overflow-hidden ${className}`}
        >
            {showImg ? (
                <img
                    key={src}
                    src={src}
                    referrerPolicy="no-referrer"
                    alt={name || ""}
                    onError={() => setFailedSrc(src)}
                    style={{ width: "100%", height: "100%", objectFit: "cover" }}
                />
            ) : customerKey ? (
                <CustomerPlaceholder seed={customerKey}/>
            ) : (
                initials(name)
            )}
        </div>
    );
}