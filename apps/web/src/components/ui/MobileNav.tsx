import React from "react";
import Image from "next/image";
import sunrise from "../views/SunriseInbox.module.css";
import { PhoneInboxIcon } from "../views/SunriseInbox";
import { LogOut, Menu, X } from "lucide-react";
import { signOut } from "next-auth/react";
import type { AlertTray } from "@/hooks/useAlertTray";
import { AlertSound } from "./Notifications";
import { timeAgo } from "@/lib/utils";
import { cn } from "@/lib/utils";
import type { NavItem, ThemeMode, ViewId } from "@/types";

interface MobileHeaderProps {
    liveCount?: number;
    navItems: NavItem[];
    view: ViewId;
    theme: ThemeMode;
    setTheme: React.Dispatch<React.SetStateAction<ThemeMode>>;
    navigate: (view: ViewId) => void;
    openThread: (id: string) => void;
    tray: AlertTray;
    onInboxSearch?: () => void;
    desktopSearch?: React.ReactNode;
}

export function MobileHeader({
    liveCount,
    navItems,
    view,
    theme,
    setTheme,
    navigate, openThread, tray, onInboxSearch, desktopSearch,
}: MobileHeaderProps): React.ReactElement {
    const {items: notifications, unread: notificationCount} = tray;
    const menu = React.useRef<HTMLDialogElement>(null);
    const alerts = React.useRef<HTMLDialogElement>(null);
    const [signingOut, setSigningOut] = React.useState(false);
    const [signOutFailed, setSignOutFailed] = React.useState(false);
    const current = navItems.find((n) => n.id === view);
    const calls = view === "calls";
    const inbox = view === "conversations";
    const desktop = desktopSearch !== undefined;
    const workspace = desktop || inbox || calls;
    return (
        <header className={cn("z-50 flex items-center", calls && !desktop && sunrise.callsBar, inbox && !desktop && sunrise.phoneInboxBar, desktop && sunrise.desktopInboxHeader, workspace ? sunrise.sunBar
            : "fixed top-0 left-0 right-0 h-14 bg-white dark:bg-gray-900 border-b border-gray-100 dark:border-gray-800 px-4 gap-3")}>
            {!desktop && <button type="button" className="h-10 w-9 grid place-items-center -ml-2 dark:text-white"
                aria-label="Workspace menu" onClick={()=>menu.current?.showModal()}>{inbox ? <PhoneInboxIcon name="menu"/> : <Menu size={19}/>}</button>}
            <dialog ref={menu} aria-label="Workspace"
                onClick={event => { if (event.target === event.currentTarget) event.currentTarget.close(); }}
                className={inbox ? sunrise.phoneWorkspaceMenu : "m-0 h-dvh max-h-dvh w-72 max-w-[90vw] p-4 bg-[#101b30] text-white backdrop:bg-black/30"}>
                <div>
                <div className="flex items-center justify-between mb-4 pl-3">
                    <strong>{inbox ? "Menu" : "Neema"}</strong>
                    <button aria-label="Close menu" className="p-3" onClick={()=>menu.current?.close()}>{inbox ? "Close" : <X size={18}/>}</button>
                </div>
                {navItems.map(item=><button key={item.id} aria-current={item.id===view?"page":undefined}
                    className="flex w-full items-center gap-3 rounded-xl px-3 py-3 text-sm aria-[current=page]:bg-amber-400 aria-[current=page]:text-gray-950"
                    onClick={()=>{menu.current?.close(); navigate(item.id as ViewId);}}>
                    {item.icon}{item.label}{!!item.badge && <span className="ml-auto">{item.badge}</span>}
                </button>)}
                <button type="button" disabled={signingOut} className="flex w-full items-center gap-3 rounded-xl px-3 py-3 text-sm"
                    onClick={async () => {
                        setSigningOut(true);
                        setSignOutFailed(false);
                        try { await signOut({ callbackUrl: "/login" }); }
                        catch { setSignOutFailed(true); setSigningOut(false); }
                    }}>
                    <LogOut size={18}/>{signingOut ? "Signing out…" : "Sign out"}
                </button>
                {signOutFailed && <p role="alert" className="px-3 py-2 text-sm">Couldn’t sign out. Try again.</p>}
                </div>
            </dialog>
            <dialog ref={alerts} aria-label="Notifications" className="m-auto mt-[64px] w-[94vw] max-w-sm max-h-[75dvh] rounded-2xl p-4 bg-white text-gray-900 dark:bg-gray-900 dark:text-white backdrop:bg-black/30">
                <div className="flex items-center justify-between">
                    <strong>Notifications</strong>
                    <button aria-label="Close notifications" className="p-3" onClick={()=>alerts.current?.close()}><X size={18}/></button>
                </div>
                <AlertSound tray={tray}/>
                {notificationCount > 0 && <button onClick={()=>tray.update("read")} className="text-sm py-3 underline">Mark all read</button>}
                {!notifications.length && <p className="text-sm py-4">No notifications this session.</p>}
                {notifications.map(n=><div key={n.id} className="border-t flex items-start gap-2 py-2 text-sm">
                    <button className="min-w-0 flex-1 break-words text-left py-1" onClick={()=>{
                        tray.update("read",n.id);
                        if (n.convId) { alerts.current?.close(); openThread(n.convId); }
                    }}>
                        {!n.read && <span className="text-orange-600" aria-label="Unread">● </span>}
                        <span className={n.read ? "font-medium" : "font-bold"}>{n.title}</span>
                        <span className="block py-1">{n.body}</span>
                        <time className="text-xs opacity-80" dateTime={n.at}>{timeAgo(n.at)}</time>
                        {n.convId && <span className="text-xs pl-3 underline">Open conversation</span>}
                    </button>
                    <button className="p-3" aria-label="Dismiss notification" onClick={()=>tray.update("dismiss",n.id)}><X size={16}/></button>
                </div>)}
                {!!notifications.length && <button className="text-sm py-3 underline" onClick={()=>tray.update("clear")}>Clear all</button>}
            </dialog>
            <Image src={workspace ? "/inbox/brand.png" : "/neema-agentic-icon.png"} alt=""
                width={workspace ? 32 : 28} height={workspace ? 32 : 28} className="rounded-lg flex-shrink-0" />
            {workspace ? (
                <div className={sunrise.heading}>
                    <strong className={sunrise.brandName}>Neema</strong>
                    {desktop && <b className={sunrise.desktopInboxLabel}>{current?.label}</b>}
                    {inbox && liveCount != null && <span title="Human-held conversations across all channels">{liveCount} live</span>}
                </div>
            ) : (
                <>
                    <span className="font-semibold text-gray-900 dark:text-white text-sm">Neema</span>
                    <span className="text-sm text-gray-500 dark:text-gray-400 font-medium">· {current?.label}</span>
                </>
            )}
            <div className="ml-auto flex items-center gap-1">
                {desktopSearch}
                {inbox && onInboxSearch && <button type="button" aria-label="Search conversations" onClick={onInboxSearch}>
                    <PhoneInboxIcon name="search"/>
                </button>}
                    <button
                        onClick={()=>alerts.current?.showModal()}
                        aria-label="Notifications"
                        className="relative w-8 h-8 flex items-center justify-center rounded-lg text-gray-400 hover:text-gray-600 hover:bg-gray-100 dark:hover:bg-gray-800 transition-all"
                    >
                        {inbox ? <PhoneInboxIcon name="bell"/> : <svg
                            className="w-4 h-4"
                            fill="none"
                            stroke="currentColor"
                            viewBox="0 0 24 24"
                        >
                            <path
                                strokeLinecap="round"
                                strokeLinejoin="round"
                                strokeWidth={2}
                                d="M15 17h5l-1.405-1.405A2.032 2.032 0 0118 14.158V11a6.002 6.002 0 00-4-5.659V5a2 2 0 10-4 0v.341C7.67 6.165 6 8.388 6 11v3.159c0 .538-.214 1.055-.595 1.436L4 17h5m6 0v1a3 3 0 11-6 0v-1m6 0H9"
                            />
                        </svg>}
                        {notificationCount > 0 && (
                            <span className="absolute -top-0.5 -right-0.5 min-w-4 h-4 px-1 rounded-full bg-red-500 text-white text-[10px] font-semibold flex items-center justify-center">
                                {notificationCount > 9 ? "9+" : notificationCount}
                            </span>
                        )}
                    </button>
                <button
                    aria-label={theme === "light" ? "Dark mode" : "Light mode"}
                    onClick={() =>
                        setTheme((t) => (t === "light" ? "dark" : "light"))
                    }
                    className="w-8 h-8 flex items-center justify-center rounded-lg text-gray-400 hover:text-gray-600 hover:bg-gray-100 dark:hover:bg-gray-800 transition-all"
                >
                    {inbox && theme === "light" ? <PhoneInboxIcon name="moon"/> : theme === "light" ? (
                        <svg
                            className="w-4 h-4"
                            fill="none"
                            stroke="currentColor"
                            viewBox="0 0 24 24"
                        >
                            <path
                                strokeLinecap="round"
                                strokeLinejoin="round"
                                strokeWidth={2}
                                d="M20.354 15.354A9 9 0 018.646 3.646 9.003 9.003 0 0012 21a9.003 9.003 0 008.354-5.646z"
                            />
                        </svg>
                    ) : (
                        <svg
                            className="w-4 h-4"
                            fill="none"
                            stroke="currentColor"
                            viewBox="0 0 24 24"
                        >
                            <path
                                strokeLinecap="round"
                                strokeLinejoin="round"
                                strokeWidth={2}
                                d="M12 3v1m0 16v1m9-9h-1M4 12H3m15.364 6.364l-.707-.707M6.343 6.343l-.707-.707m12.728 0l-.707.707M6.343 17.657l-.707.707M16 12a4 4 0 11-8 0 4 4 0 018 0z"
                            />
                        </svg>
                    )}
                </button>
            </div>
        </header>
    );
}

interface MobileBottomNavProps {
    navItems: NavItem[];
    view: ViewId;
    setView: (id: ViewId) => void;
    workspaceLayout: boolean;
}

export function MobileBottomNav({
    navItems,
    view,
    setView,
    workspaceLayout,
}: MobileBottomNavProps): React.ReactElement {
    return (
        <nav aria-label="Main navigation" className={cn(
            // Team's bottom sheets use z-50 and render before the dock. Keep
            // their Create, Save and Cancel buttons above it on narrow phones.
            view === "agents" ? "z-40" : "z-50", "flex border-t", sunrise.mobileDock,
            workspaceLayout ? sunrise.inboxDock
                : "fixed bottom-0 left-0 right-0 bg-white dark:bg-gray-900 border-gray-100 dark:border-gray-800 pb-safe",
        )}>
            {navItems.slice(0, 5).map((item) => {
                const isActive = view === item.id;
                return (
                    <button
                        key={item.id}
                        onClick={() => setView(item.id as ViewId)}
                        aria-current={isActive ? "page" : undefined}
                        className={cn(
                            "flex-1 flex flex-col items-center justify-center gap-1 py-2 min-h-[56px] relative touch-manipulation transition-colors",
                            isActive ? "text-amber-500" : "text-gray-400",
                        )}
                    >
                        {isActive && !workspaceLayout && (
                            <div className="absolute top-0 left-1/4 right-1/4 h-0.5 bg-amber-500 rounded-b-full" />
                        )}
                        <span className={cn("text-xl leading-none", workspaceLayout && sunrise.dockIcon)} aria-hidden="true">
                            {item.icon}
                        </span>
                        <span
                            className={cn(
                                "text-[10px] font-medium",
                                isActive ? "text-amber-500" : "text-gray-400",
                            )}
                        >
                            {item.label}
                        </span>
                        {item.badge != null && (
                            <span className={cn("absolute top-2 left-1/2 ml-2 bg-amber-500 text-white text-[10px] font-bold rounded-full min-w-[14px] h-[14px] flex items-center justify-center px-0.5",
                                workspaceLayout && sunrise.dockBadge)}>
                                {item.badge}
                            </span>
                        )}
                    </button>
                );
            })}
        </nav>
    );
}
