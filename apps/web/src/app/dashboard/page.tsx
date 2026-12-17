"use client";
import React, { useState, useCallback, useEffect, useMemo, useRef } from "react";
import dynamic from "next/dynamic";
import { signOut, useSession } from "next-auth/react";
import { useRouter } from "next/navigation";

import { useIsMobile } from "@/hooks/useIsMobile";
import { usePolling } from "@/hooks/useApi";
import { useInbox } from "@/hooks/useInbox";

import {
    conversationsApi,
    agentsApi,
    catalogApi,
    ordersApi,
    profileApi,
    mapConversation,
    mapAgent,
    mapCatalogItem,
    mapOrder,
} from "@/lib/api";

import { Toast } from "@/components/ui/Toast";
import { Sidebar } from "@/components/ui/Sidebar";
import { MobileHeader, MobileBottomNav } from "@/components/ui/MobileNav";
import { SessionExpiredModal } from "@/components/ui/SessionExpiredModal";
import { useAlertTray } from "@/hooks/useAlertTray";

import { CallStage, CallBar, CallCovered } from "@/components/CallStage";

// ── Code splitting: ship the inbox, stream the rest ───────────────────────────
// The dashboard used to be ONE 303 KB chunk holding all eleven views, so an
// agent waited for Orders, Reports, Settings and Catalog to download, parse and
// execute before the inbox could paint — every load, on a Nairobi phone.
// The inbox is the landing view, so it stays a static import (no lazy flash on
// the screen everyone opens first). The other ten load on demand, and are then
// warmed during the browser's idle time (see the prefetch effect below) so
// switching tabs stays instant. Nothing is removed; it simply arrives in the
// order it is needed.
import { ConversationsView } from "@/components/views/ConversationsView";
import inboxStyles from "@/components/views/SunriseInbox.module.css";

const ViewFallback = () => (
    // Matches the app's surface so a switch never flashes white. aria-busy keeps
    // screen readers honest about the momentary load.
    <div
        aria-busy="true"
        className="flex h-full w-full items-center justify-center bg-background"
    >
        <div className="h-8 w-8 animate-spin rounded-full border-2 border-muted-foreground/25 border-t-muted-foreground/70" />
    </div>
);

const lazyView = <P,>(load: () => Promise<React.ComponentType<P>>) =>
    dynamic(load, { loading: ViewFallback, ssr: false });

const OrdersView   = lazyView(() => import("@/components/views/OrdersView").then(m => m.OrdersView));
const AgentsView   = lazyView(() => import("@/components/views/AgentsView").then(m => m.AgentsView));
const CatalogView  = lazyView(() => import("@/components/views/CatalogView").then(m => m.CatalogView));
const OverviewView = lazyView(() => import("@/components/views/OverviewView").then(m => m.OverviewView));
const LeadsView    = lazyView(() => import("@/components/views/LeadsView").then(m => m.LeadsView));
const CallsView    = lazyView(() => import("@/components/views/CallsView").then(m => m.CallsView));
const DealsView    = lazyView(() => import("@/components/views/DealsView").then(m => m.DealsView));
const ReportsView  = lazyView(() => import("@/components/views/ReportsView").then(m => m.ReportsView));
const PerformanceView = lazyView(() => import("@/components/views/PerformanceView").then(m => m.PerformanceView));
const ProfileView  = lazyView(() => import("@/components/views/ProfileView").then(m => m.ProfileView));
const SettingsView = lazyView(() => import("@/components/views/SettingsView").then(m => m.SettingsView));

// Warmed after the inbox is interactive, cheapest-first, one at a time. By the
// time an agent reaches for Orders or Reports the chunk is already in cache, so
// the split costs them nothing.
const PREFETCH_VIEWS = [
    () => import("@/components/views/OrdersView"),
    () => import("@/components/views/CallsView"),
    () => import("@/components/views/DealsView"),
    () => import("@/components/views/LeadsView"),
    () => import("@/components/views/OverviewView"),
    () => import("@/components/views/ReportsView"),
    () => import("@/components/views/PerformanceView"),
    () => import("@/components/views/CatalogView"),
    () => import("@/components/views/AgentsView"),
    () => import("@/components/views/ProfileView"),
    () => import("@/components/views/SettingsView"),
];

import { getAgentPermissions, PERMS } from "@/lib/permissions";

// ── Notification hook ─────────────────────────────────────────────────────────
import {
    useAgentNotifications,
    type AgentNotification,
} from "@/lib/websocket";

import type {
    Conversation,
    MessagesMap,
    Agent,
    Order,
    CatalogItem,
    ToastState,
    Session,
    NavItem,
    ViewId,
    ThemeMode,
    ToastType,
    OpenChatRequest,
} from "@/types";

const Icon = ({ d }: { d: string }) => (
    <svg
        className="w-5 h-5"
        fill="none"
        stroke="currentColor"
        viewBox="0 0 24 24"
    >
        <path
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth={1.8}
            d={d}
        />
    </svg>
);

function LoadingScreen() {
    return (
        <div className="flex h-screen items-center justify-center" style={{ backgroundColor: "#f7f8f5" }}>
            <div className="text-center">
                <div
                    className="w-8 h-8 border-2 border-t-transparent rounded-full animate-spin mx-auto mb-3"
                    style={{ borderColor: "#589b31", borderTopColor: "transparent" }}
                />
                <p className="text-sm" style={{ color: "#8a9e80", fontFamily: "'Manrope', sans-serif" }}>
                    Loading Neema…
                </p>
            </div>
        </div>
    );
}

export default function NeemaDashboard(): React.ReactElement {
    const { data: nextAuthSession, status: authStatus, update: updateSession } = useSession();
    const router = useRouter();

    const [theme, setTheme] = useState<ThemeMode>("light");
    const [view, setView] = useState<ViewId>("conversations");
    // Cross-view request to open a specific customer's conversation in the inbox
    // (e.g. from the Calls view "message" action → open the thread in-app, not a
    // WhatsApp popup). Holds a wa_id / external_id — plus, from a call, the
    // thread id and a reply to pre-fill; ConversationsView consumes it. A live
    // call keeps running (minimised) through the switch.
    const [openConvKey, setOpenConvKey] = useState<OpenChatRequest | null>(null);
    const openConversationFor = useCallback((req: string | OpenChatRequest) => {
        setOpenConvKey(typeof req === "string" ? { key: req } : req);
        setView("conversations");
    }, []);
    // Settings → WhatsApp calling (from a call refusal only an admin can fix).
    const openCallingSettings = useCallback(() => {
        setView("settings");
        let tries = 0;
        const find = () => {
            const el = document.getElementById("whatsapp-calling");
            if (el) { el.scrollIntoView({ block: "start" }); el.focus({ preventScroll: true }); return; }
            if (++tries < 30) setTimeout(find, 100);
        };
        setTimeout(find, 50);
    }, []);
    // Cross-view request to focus the Calls console on one customer's history
    // (deep-linked from the hub's order page). Holds a wa_id; CallsView consumes it.
    const [callsFocusKey, setCallsFocusKey] = useState<string | null>(null);
    const [messages, setMessages] = useState<MessagesMap>({});
    const [toast, setToast] = useState<ToastState | null>(null);
    // Start with the icon rail and let staff expand it for navigation labels.
    const [sidebarCollapsed, setSidebarCollapsed] = useState<boolean>(true);
    const [callsSidebarCollapsed, setCallsSidebarCollapsed] = useState(false);
    const [sessionExpired, setSessionExpired] = useState(false);
    const isMobile = useIsMobile();
    // A chat open on a phone takes the row the "Neema · Inbox" bar used.
    const [mobileThreadOpen, setMobileThreadOpen] = useState(false);
    const [mobileInboxSearch, setMobileInboxSearch] = useState(false);
    useEffect(() => {
        if (view !== "conversations" || !isMobile) setMobileInboxSearch(false);
    }, [view, isMobile]);
    const hideMobileHeader = isMobile && view === "conversations" && mobileThreadOpen;

    // ── Deep links (?open=<wa_id> opens the chat; ?view=calls&caller=<wa_id>
    // focuses the call console) — how the hub's order page jumps straight to a
    // customer inside Neema. Stashed on mount so a login round-trip doesn't
    // lose them (the /login redirect drops the query string), consumed once
    // authenticated, then stripped so a refresh doesn't replay them. ──────────
    useEffect(() => {
        const qs = window.location.search;
        if (qs.length > 1) sessionStorage.setItem("neema:deeplink", qs);
    }, []);
    useEffect(() => {
        if (authStatus !== "authenticated") return;
        const raw = window.location.search.length > 1
            ? window.location.search
            : sessionStorage.getItem("neema:deeplink") ?? "";
        sessionStorage.removeItem("neema:deeplink");
        if (!raw) return;
        const params = new URLSearchParams(raw);
        const conversation = params.get("conversation");
        const open = params.get("open");
        const openRef = params.get("ref");
        const viewParam = params.get("view") as ViewId | null;
        const caller = params.get("caller");
        const views: ViewId[] = ["conversations", "calls", "orders", "deals", "leads",
            "reports", "performance", "agents", "catalog", "overview", "profile", "settings"];
        if (conversation && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(conversation)) {
            openConversationFor({ key: "", conversationId: conversation });
        } else if (open) {
            openConversationFor(openRef ? `${open}|${openRef}` : open);
        } else if (viewParam && views.includes(viewParam)) {
            setView(viewParam);
            if (viewParam === "calls" && caller) setCallsFocusKey(caller);
        }
        window.history.replaceState(null, "", window.location.pathname);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [authStatus]);

    // ── Notification state ────────────────────────────────────────────────────


    // ── Logged-in agent profile (name + email from /api/admin/me) ─────────────
    const [agentProfile, setAgentProfile] = useState<{ name: string; email: string } | null>(null);

    // Ref guard — prevents parallel 401s from re-triggering the modal
    const sessionExpiredRef = useRef(false);
    // Snapshot of the expired token so the modal can detect when a genuinely new one arrives
    const expiredTokenRef = useRef<string | undefined>(undefined);

    // Update page title
    useEffect(() => {
        const labels: Record<string, string> = {
            conversations: "Inbox", calls: "Calls", orders: "Orders", leads: "Leads",
            overview: "Analytics", catalog: "Catalog", agents: "Team",
            profile: "Profile", settings: "Settings", reports: "Reports",
            performance: "Performance",
        };
        document.title = `${labels[view] ?? view} | Neema`;
    }, [view]);

    // ── Redirect if unauthenticated ───────────────────────────────────────────
    useEffect(() => {
        if (authStatus === "unauthenticated") router.push("/login");
    }, [authStatus, router]);

    // ── Theme ─────────────────────────────────────────────────────────────────
    useEffect(() => {
        const root = document.documentElement;
        if (theme === "dark") root.classList.add("dark");
        else root.classList.remove("dark");
    }, [theme]);

    // ── Write BOTH tokens synchronously in the render body ───────────────────
    const accessToken  = (nextAuthSession as any)?.accessToken  as string | undefined;
    const refreshToken = (nextAuthSession as any)?.refreshToken as string | undefined;
    if (typeof window !== "undefined") {
        if (accessToken)  (window as any).__neema_token         = accessToken;
        if (refreshToken) (window as any).__neema_refresh_token = refreshToken;
    }
    const hasToken = Boolean(accessToken);

    // ── Fetch the logged-in agent's name + email from /api/admin/me ──────────
    // NextAuth's login response only returns tokens + role — not name/email.
    // We call /me as soon as the token is ready to populate the sidebar/popup.
    useEffect(() => {
        if (!hasToken) return;
        let cancelled = false;
        const fetchProfile = (attempt = 1) => {
            profileApi
                .me()
                .then((data: any) => {
                    if (!cancelled) {
                        setAgentProfile({
                            name:  data.name  || "",
                            email: data.email || "",
                        });
                    }
                })
                .catch(() => {
                    // Retry up to 3 times with backoff (token may not be flushed yet)
                    if (!cancelled && attempt < 3) {
                        setTimeout(() => fetchProfile(attempt + 1), attempt * 500);
                    }
                });
        };
        fetchProfile();
        return () => { cancelled = true; };
    }, [hasToken]);

    // ── Listen for session-expired events dispatched by api.ts ───────────────
    useEffect(() => {
        let bail: ReturnType<typeof setTimeout> | undefined;
        const handler = () => {
            if (!sessionExpiredRef.current) {
                sessionExpiredRef.current = true;
                expiredTokenRef.current = typeof window !== "undefined"
                    ? (window as any).__neema_token
                    : undefined;
                setSessionExpired(true);
                // The modal is the nice path — but if it never mounts (a
                // hydration crash took the tree down: the zombie dashboard of
                // 2026-08-19, spinners over 401s) or re-auth stalls, the user
                // must still LAND somewhere they can sign in. Two minutes is
                // enough to type a password; then the login page it is.
                bail = setTimeout(() => {
                    if (sessionExpiredRef.current) {
                        window.location.href = "/login";
                    }
                }, 120_000);
            }
        };
        window.addEventListener("neema:session-expired", handler);
        return () => {
            window.removeEventListener("neema:session-expired", handler);
            if (bail) clearTimeout(bail);
        };
    }, []);

    // ── Detect NextAuth-level refresh failures ────────────────────────────────
    useEffect(() => {
        const err = (nextAuthSession as any)?.error;
        if (err === "RefreshTokenExpired" || err === "RefreshTokenMissing") {
            if (!sessionExpiredRef.current) {
                sessionExpiredRef.current = true;
                expiredTokenRef.current = accessToken;
                setSessionExpired(true);
            }
        }
    }, [nextAuthSession, accessToken]);

    // ── Warm the split-out view chunks while the browser is idle ──────────────
    // Code splitting must not turn into a wait the first time someone opens
    // Orders. These fetch one at a time in requestIdleCallback slices, so they
    // never compete with the inbox's own paint, its data, or a live message
    // arriving — and by the time a tab is clicked the chunk is already cached.
    useEffect(() => {
        if (!hasToken) return;               // not signed in — nothing to warm
        let cancelled = false;
        let handle: number | undefined;
        const ric: typeof requestIdleCallback =
            typeof requestIdleCallback === "function"
                ? requestIdleCallback
                : ((cb: IdleRequestCallback) =>
                      window.setTimeout(() => cb({ didTimeout: false, timeRemaining: () => 50 } as IdleDeadline), 300)) as typeof requestIdleCallback;

        let i = 0;
        const warmNext = () => {
            if (cancelled || i >= PREFETCH_VIEWS.length) return;
            const load = PREFETCH_VIEWS[i++];
            // A failed prefetch is harmless: the real import retries on click.
            load().catch(() => {}).finally(() => {
                if (!cancelled) handle = ric(warmNext);
            });
        };
        handle = ric(warmNext);
        return () => {
            cancelled = true;
            if (handle !== undefined && typeof cancelIdleCallback === "function") {
                cancelIdleCallback(handle);
            }
        };
    }, [hasToken]);

    // ── Live data polling — gated on hasToken ─────────────────────────────────
    // The WebSocket is the primary transport (notification handler below
    // refetches on relevant events); these polls are the missed-event fallback,
    // so they run at a slow cadence.
    // cacheKey => stale-while-revalidate: a refresh paints instantly from the
    // last snapshot while the real fetch replaces it in the background.
    // The inbox pages itself, one page of people at a time, and counts its
    // badges on the server. It used to fetch EVERY conversation here — 14,000
    // rows, 13 MB — every 60 seconds. See hooks/useInbox.ts.
    const agentId = ((nextAuthSession as any)?.user?.id as string | undefined) ?? null;
    const tray = useAlertTray(agentId);
    const receiveAlert = tray.receive;
    const inbox = useInbox(hasToken, agentId);
    const refetchConversations = inbox.refresh;

    const { data: rawAgents, refetch: refetchAgents } = usePolling(
        () => (hasToken ? agentsApi.list() : Promise.resolve(null)),
        180000,
        [hasToken],
        "agents",
    );

    const { data: rawCatalog, refetch: refetchCatalog } = usePolling(
        () => (hasToken ? catalogApi.list() : Promise.resolve(null)),
        300000,
        [hasToken],
        "catalog",
    );

    const agents: Agent[]        = useMemo(() => (rawAgents ?? []).map(mapAgent), [rawAgents]);
    // ── Session ───────────────────────────────────────────────────────────────
    // Prefer agentProfile (fetched from /me) over NextAuth session fields,
    // since the login response doesn't include name/email in the JWT.
    const session: Session = {
        user: {
            email: agentProfile?.email || (nextAuthSession?.user?.email as string) || "",
            name:  agentProfile?.name  || (nextAuthSession?.user?.name  as string) || "",
            role:  ((nextAuthSession as any)?.role ?? "agent") as "admin" | "agent",
        },
    };

    // The spelling typed at sign-in can differ from the saved email until /me loads.
    const currentAgent = agents.find((a) => a.id === agentId);

    const can = (perm: string): boolean =>
        currentAgent ? getAgentPermissions(currentAgent as any).includes(perm) : false;

    const orderViewer = hasToken && can(PERMS.VIEW_ORDERS) ? currentAgent?.id : undefined;
    // Never persist a shared financial snapshot across staff sessions.
    const { data: rawOrders, refetch: refetchOrders } = usePolling(
        async () => orderViewer ? {viewer: orderViewer, rows: await ordersApi.list()} : null,
        90000,
        [orderViewer],
    );

    // ── Map API data to UI types ──────────────────────────────────────────────
    // Memoized on the raw poll payloads (which useApi only replaces when the
    // data actually changed), so unchanged polls keep stable array identities
    // and the views below skip re-rendering.
    const catalog: CatalogItem[] = useMemo(() => (rawCatalog ?? []).map(mapCatalogItem), [rawCatalog]);
    const orders: Order[]        = useMemo(() => orderViewer && rawOrders?.viewer === orderViewer ? rawOrders.rows.map(mapOrder) : [], [rawOrders, orderViewer]);

    // Every conversation loaded so far — the inbox's lookup cache, not the page.
    const conversations = inbox.conversations;

    // ── Setters ───────────────────────────────────────────────────────────────
    const setConversations = inbox.setConversations;

    const setAgents = useCallback(
        (_updater: React.SetStateAction<Agent[]>) => {
            setTimeout(refetchAgents, 1000);
        },
        [refetchAgents],
    );
    const setCatalog = useCallback(
        (_updater: React.SetStateAction<CatalogItem[]>) => {
            setTimeout(refetchCatalog, 1000);
        },
        [refetchCatalog],
    );
    const setOrders = useCallback(
        (_updater: React.SetStateAction<Order[]>) => {
            setTimeout(refetchOrders, 1000);
        },
        [refetchOrders],
    );

    // ── Toast ─────────────────────────────────────────────────────────────────
    const showToast = useCallback(
        (msg: string, type: ToastType = "success"): void => {
            setToast({ msg, type });
            setTimeout(() => setToast(null), 3500);
        },
        [],
    );

    // ── Agent notifications via WebSocket ─────────────────────────────────────
    useAgentNotifications(
        useCallback(
            (n: AgentNotification) => {
                const silent = receiveAlert(n);

                // Show an in-app toast as well
                showToast(`${n.title}: ${n.body}`, "info");

                // Push events drive freshness (polls are just the fallback):
                // refetch the affected list shortly after the event lands.
                const t = String(n.type ?? "");
                if (["new_conversation", "human_transfer", "intercept", "transfer",
                     "media_escalation"].includes(t)) {
                    setTimeout(refetchConversations, 800);
                } else if (t === "order_update") {
                    setTimeout(refetchOrders, 800);
                }

                // Browser push notification (only if permission already granted)
                if (
                    typeof Notification !== "undefined" &&
                    Notification.permission === "granted"
                ) {
                    try { new Notification(n.title, {
                        ...(silent ? {silent:true} : {}),
                        body: n.body,
                        icon: "/favicon.ico",
                    }); } catch { /* Some mobile browsers only support service-worker notifications. */ }
                }
            },
            [showToast, refetchConversations, refetchOrders, receiveAlert],
        ),
    );

    // ── Re-auth success ───────────────────────────────────────────────────────
    const handleReauthSuccess = useCallback(async (freshToken: string) => {
        if (typeof window !== "undefined") {
            (window as any).__neema_token = freshToken;
        }
        await updateSession();
        expiredTokenRef.current = undefined;
        sessionExpiredRef.current = false;
        setSessionExpired(false);
        refetchConversations();
        refetchAgents();
        refetchOrders();
        refetchCatalog();
    }, [updateSession, refetchConversations, refetchAgents, refetchOrders, refetchCatalog]);

    const isAdmin =
        session.user.role === "admin" ||
        currentAgent?.role === "admin" ||
        (currentAgent as any)?.is_superuser === true ||
        can(PERMS.MANAGE_AGENTS);

    // ── Badges ────────────────────────────────────────────────────────────────
    // Counted by the server over ALL conversations; the loaded rows are a page.
    const humanConvs    = inbox.summary?.human ?? 0;
    const pendingOrders = orders.filter((o) => o.status === "pending").length;

    // Only block on auth when there's nothing to paint — with a snapshot the
    // dashboard renders instantly and the session resolves in the background
    // (an expired session still redirects to /login the moment it's known).
    if (authStatus === "loading" && conversations.length === 0) return <LoadingScreen />;

    // ── Nav ───────────────────────────────────────────────────────────────────
    const baseNavItems: NavItem[] = [
        {
            id: "conversations",
            icon: <Icon d="M8 12h.01M12 12h.01M16 12h.01M21 12c0 4.418-4.03 8-9 8a9.863 9.863 0 01-4.255-.949L3 20l1.395-3.72C3.512 15.042 3 13.574 3 12c0-4.418 4.03-8 9-8s9 3.582 9 8z" />,
            label: "Inbox",
            badge: humanConvs || null,
        },
        {
            id: "calls" as ViewId,
            icon: <Icon d="M3 5a2 2 0 012-2h3.28a1 1 0 01.948.684l1.498 4.493a1 1 0 01-.502 1.21l-2.257 1.13a11.042 11.042 0 005.516 5.516l1.13-2.257a1 1 0 011.21-.502l4.493 1.498a1 1 0 01.684.949V19a2 2 0 01-2 2h-1C9.716 21 3 14.284 3 6V5z" />,
            label: "Calls",
            badge: null,
        },
        {
            id: "orders",
            icon: <Icon d="M20 7l-8-4-8 4m16 0l-8 4m8-4v10l-8 4m0-10L4 7m8 4v10M4 7v10l8 4" />,
            label: "Orders",
            badge: pendingOrders || null,
        },
        ...(can(PERMS.VIEW_REPORTS)
            ? [{
                id: "reports" as ViewId,
                icon: <Icon d="M9 17v-2m3 2v-4m3 4v-6m2 10H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />,
                label: "Reports",
                badge: null,
            },
            {
                id: "performance" as ViewId,
                icon: <Icon d="M13 7h8m0 0v8m0-8l-8 8-4-4-6 6" />,
                label: "Performance",
                badge: null,
            }] : []),
        ...(can(PERMS.VIEW_LEADS)
            ? [{
                id: "deals" as ViewId,
                icon: <Icon d="M13 10V3L4 14h7v7l9-11h-7z" />,
                label: "Deals",
                badge: null,
            },
            {
                id: "leads" as ViewId,
                icon: <Icon d="M3 21v-4m0 0V5a2 2 0 012-2h6.5l1 1H21l-3 6 3 6h-8.5l-1-1H5a2 2 0 00-2 2zm9-13.5V9" />,
                label: "Leads",
                badge: null,
            }] : []),
        ...(can(PERMS.VIEW_ANALYTICS)
            ? [{
                id: "overview" as ViewId,
                icon: <Icon d="M9 19v-6a2 2 0 00-2-2H5a2 2 0 00-2 2v6a2 2 0 002 2h2a2 2 0 002-2zm0 0V9a2 2 0 012-2h2a2 2 0 012 2v10m-6 0a2 2 0 002 2h2a2 2 0 002-2m0 0V5a2 2 0 012-2h2a2 2 0 012 2v14a2 2 0 01-2 2h-2a2 2 0 01-2-2z" />,
                label: "Analytics",
            }] : []),
        ...(can(PERMS.VIEW_CATALOG)
            ? [{
                id: "catalog" as ViewId,
                icon: <Icon d="M4 6h16M4 10h16M4 14h16M4 18h16" />,
                label: "Catalog",
            }] : []),
        ...(can(PERMS.MANAGE_AGENTS)
            ? [{
                id: "agents" as ViewId,
                icon: <Icon d="M17 20h5v-2a3 3 0 00-5.356-1.857M17 20H7m10 0v-2c0-.656-.126-1.283-.356-1.857M7 20H2v-2a3 3 0 015.356-1.857M7 20v-2c0-.656.126-1.283.356-1.857m0 0a5.002 5.002 0 019.288 0M15 7a3 3 0 11-6 0 3 3 0 016 0z" />,
                label: "Team",
            }] : []),
        {
            id: "profile",
            icon: <Icon d="M16 7a4 4 0 11-8 0 4 4 0 018 0zM12 14a7 7 0 00-7 7h14a7 7 0 00-7-7z" />,
            label: "Profile",
        },
    ];

    const desktopNavItems: NavItem[] = [
        ...baseNavItems.slice(0, -1),
        ...(can(PERMS.MANAGE_SETTINGS)
            ? [{
                id: "settings" as ViewId,
                icon: <Icon d="M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.065 2.572c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.572 1.065c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.065-2.572c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065z M15 12a3 3 0 11-6 0 3 3 0 016 0z" />,
                label: "Settings",
            }] : []),
        baseNavItems[baseNavItems.length - 1],
    ];

    const viewProps = { onToast: showToast, isMobile };

    const viewComponents: Record<ViewId, React.ReactElement> = {
        conversations: (
            <ConversationsView
                conversations={conversations}
                setConversations={setConversations}
                messages={messages}
                setMessages={setMessages}
                agents={agents}
                orders={orders}
                refetchConversations={refetchConversations}
                openConvKey={openConvKey}
                onConsumeOpenConvKey={() => setOpenConvKey(null)}
                freshLoaded={inbox.freshLoaded}
                canManageOrders={can(PERMS.MANAGE_ORDERS)}
                canSeePayments={can(PERMS.VIEW_CONVERSATIONS) && can(PERMS.VIEW_ORDERS)}
                inbox={inbox}
                onMobileThreadOpen={setMobileThreadOpen}
                mobileSearchOpen={mobileInboxSearch}
                closeMobileSearch={() => setMobileInboxSearch(false)}
                desktopRail={<nav className={inboxStyles.desktopRail} aria-label="Main navigation">
                    {desktopNavItems.map(item => <button key={item.id} type="button"
                        aria-current={item.id === "conversations" ? "page" : undefined}
                        onClick={() => setView(item.id as ViewId)}>
                        {item.icon}<span>{item.label}</span>
                    </button>)}
                    <button type="button" className={inboxStyles.railSignOut}
                        onClick={() => void signOut({callbackUrl: "/login"}).catch(() => showToast("Couldn’t sign out. Try again.", "error"))}>
                        <span>Sign out</span>
                    </button>
                </nav>}
                desktopHeader={search => <MobileHeader
                    desktopSearch={search}
                    liveCount={inbox.summary?.human}
                    navItems={desktopNavItems}
                    navigate={setView}
                    tray={tray}
                    openThread={id => openConversationFor({key: id, conversationId: id})}
                    view="conversations"
                    theme={theme}
                    setTheme={setTheme}
                />}
                {...viewProps}
            />
        ),
        orders: (
            <OrdersView
                orders={orders}
                setOrders={setOrders}
                refetchOrders={refetchOrders}
                {...viewProps}
            />
        ),
        calls: (
            <CallsView
                conversations={conversations}
                canViewHistory={can(PERMS.VIEW_CONVERSATIONS)}
                canSeeOrders={can(PERMS.VIEW_CONVERSATIONS) && can(PERMS.VIEW_ORDERS)}
                onOpenConversation={openConversationFor}
                focusWaId={callsFocusKey}
                onConsumeFocus={() => setCallsFocusKey(null)}
                {...viewProps}
            />
        ),
        deals: <DealsView onOpenConversation={openConversationFor} {...viewProps} />,
        leads: <LeadsView {...viewProps} />,
        reports: (
            <ReportsView
                agents={agents}
                orders={orders}
                {...viewProps}
            />
        ),
        performance: <PerformanceView {...viewProps} />,
        agents: (
            <AgentsView
                agents={agents}
                setAgents={setAgents}
                refetchAgents={refetchAgents}
                {...viewProps}
            />
        ),
        catalog: (
            <CatalogView
                catalog={catalog}
                setCatalog={setCatalog}
                refetchCatalog={refetchCatalog}
                {...viewProps}
            />
        ),
        overview: (
            <OverviewView
                conversations={conversations}
                agents={agents}
                orders={orders}
                catalog={catalog}
                {...viewProps}
            />
        ),
        profile: (
            <ProfileView
                agent={currentAgent}
                theme={theme}
                setTheme={setTheme}
                refetchAgents={refetchAgents}
                {...viewProps}
            />
        ),
        settings: <SettingsView {...viewProps} canManageCalling={can(PERMS.MANAGE_SETTINGS)} />,
    };

    return (
        <div
            className="flex h-dvh overflow-hidden text-stone-900"
            style={{ backgroundColor: "#f7f8f5", fontFamily: "'Manrope', system-ui, sans-serif" }}
        >
            <style>{`
        @import url('https://fonts.googleapis.com/css2?family=Manrope:wght@400;500;600;700;800&family=DM+Serif+Display:ital@0;1&family=DM+Mono:wght@400;500&display=swap');
        * { font-family: 'Manrope', system-ui, sans-serif; }
        :root {
            --accent: #589b31;
            --accent-hover: #427425;
            --surface: #ffffff;
            --border: #e8ebe3;
            --text: #1c2917;
            --text-muted: #8a9e80;
        }
        .scrollbar-none::-webkit-scrollbar { display: none; }
        .scrollbar-none { scrollbar-width: none; }
        .h-dvh { height: 100dvh; }
        .pb-safe { padding-bottom: env(safe-area-inset-bottom, 0px); }
        @keyframes fadeIn { from { opacity: 0; } to { opacity: 1; } }
        .animate-in { animation: fadeIn 0.18s ease; }
        *:focus-visible { outline: 2px solid #589b31; outline-offset: 2px; border-radius: 6px; }
        input, textarea, select { font-family: inherit; }
        button { transition: background-color 0.15s ease, border-color 0.15s ease, box-shadow 0.15s ease, opacity 0.15s ease; }
        ::-webkit-scrollbar { width: 4px; height: 4px; }
        ::-webkit-scrollbar-track { background: transparent; }
        ::-webkit-scrollbar-thumb { background: #dde4d6; border-radius: 3px; }
        ::-webkit-scrollbar-thumb:hover { background: #c5d0bc; }
      `}</style>

            <Toast toast={toast} isMobile={isMobile} />

            {!isMobile && view !== "conversations" && (
                <Sidebar
                    navItems={desktopNavItems}
                    view={view}
                    setView={setView}
                    collapsed={view === "calls" ? callsSidebarCollapsed : sidebarCollapsed}
                    setCollapsed={view === "calls" ? setCallsSidebarCollapsed : setSidebarCollapsed}
                    session={session}
                    theme={theme}
                    setTheme={setTheme}
                    tray={tray}
                    openThread={id => openConversationFor({ key: id, conversationId: id })}
                />
            )}

            <div className="flex flex-col flex-1 overflow-hidden">
                {isMobile && !hideMobileHeader && !(view === "conversations" && mobileInboxSearch) && (
                    <MobileHeader
                        liveCount={inbox.summary?.human}
                        onInboxSearch={() => setMobileInboxSearch(true)}
                        navItems={desktopNavItems}
                        navigate={setView}
                        tray={tray}
                        openThread={id => openConversationFor({ key: id, conversationId: id })}
                        view={view}
                        theme={theme}
                        setTheme={setTheme}
                    />
                )}
                <main
                    className="relative flex flex-col flex-1 overflow-hidden"
                    style={{ marginTop: isMobile && view !== "conversations" && view !== "calls" ? 56 : 0 }}
                >
                    {/* A minimised call (and "{First} allowed calls") sits in the
                        flow above the view, so it never covers the view's header. */}
                    <CallBar />
                    <CallCovered className="relative flex flex-1 min-h-0 overflow-hidden">
                        {viewComponents[view]}
                    </CallCovered>
                    {/* Incoming/active call takes over the content area — sidebar
                        stays visible, matching the Figma. "Chat" / "Open chat"
                        on the card opens the customer's thread here. */}
                    <CallStage onOpenConversation={openConversationFor} desktopCalls={!isMobile && view === "calls"}
                        onOpenCallingSettings={can(PERMS.MANAGE_SETTINGS) ? openCallingSettings : undefined} />
                </main>
                {isMobile && (view !== "conversations" || hideMobileHeader) && (
                    <MobileBottomNav
                        navItems={baseNavItems}
                        view={view}
                        setView={setView}
                        workspaceLayout={(view === "conversations" && !hideMobileHeader) || view === "calls"}
                    />
                )}
            </div>

            {/* Session-expired modal — overlay on live dashboard, no redirect */}
            {sessionExpired && (
                <SessionExpiredModal
                    email={(nextAuthSession?.user?.email as string) ?? ""}
                    onSuccess={handleReauthSuccess}
                    expiredToken={expiredTokenRef.current}
                />
            )}
        </div>
    );
}
