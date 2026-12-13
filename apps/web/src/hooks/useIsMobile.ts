import { useState, useEffect } from "react";

export function useIsMobile(): boolean {
    return useMaxWidth(767);
}

export function useMaxWidth(maxWidth: number): boolean {
    const [isMobile, setIsMobile] = useState<boolean>(false);

    useEffect(() => {
        const mq = window.matchMedia(`(max-width: ${maxWidth}px)`);
        setIsMobile(mq.matches);
        const handler = (e: MediaQueryListEvent) => setIsMobile(e.matches);
        mq.addEventListener("change", handler);
        return () => mq.removeEventListener("change", handler);
    }, [maxWidth]);

    return isMobile;
}
