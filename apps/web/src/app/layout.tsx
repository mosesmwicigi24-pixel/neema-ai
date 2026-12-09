import type { Metadata, Viewport } from "next";
import Providers from "@/components/providers";
import "./globals.css";

// The mobile composer contract: on browsers that support it (Android Chrome),
// the layout itself shrinks when the keyboard opens, so the reply box lands
// above the keyboard natively; on iOS Safari (which ignores interactiveWidget)
// the visualViewport lift in ConversationsView translates it up instead.
export const viewport: Viewport = {
    width: "device-width",
    initialScale: 1,
    viewportFit: "cover",
    interactiveWidget: "resizes-content",
};

export const metadata: Metadata = {
    title: {
        default: "Neema — Bethany House",
        template: "%s | Neema",
    },
    description: "AI-powered customer engagement platform for Bethany House",
    icons: {
        icon: [{ url: "/favicon-transparent.png", type: "image/png", sizes: "64x64" }],
    },
};

export default function RootLayout({
    children,
}: {
    children: React.ReactNode;
}) {
    return (
        <html lang="en" suppressHydrationWarning>
            <head>
                <link rel="preconnect" href="https://fonts.googleapis.com" />
                <link rel="preconnect" href="https://fonts.gstatic.com" crossOrigin="anonymous" />
                <link
                    href="https://fonts.googleapis.com/css2?family=Manrope:wght@400;500;600;700;800&family=DM+Serif+Display:ital@0;1&family=DM+Mono:wght@400;500&display=swap"
                    rel="stylesheet"
                />
            </head>
            <body>
                <Providers>{children}</Providers>
            </body>
        </html>
    );
}
