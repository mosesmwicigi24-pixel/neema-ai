import styles from "../views/SunriseInbox.module.css";
import type { NavItem, ViewId } from "@/types";

interface SidebarProps {
    navItems: NavItem[];
    view: ViewId;
    setView: (view: ViewId) => void;
    onSignOut: () => void;
}

export function Sidebar({ navItems, view, setView, onSignOut }: SidebarProps) {
    return (
        <nav className={styles.desktopRail} aria-label="Main navigation">
            <div className={styles.railItems}>
                {navItems.map(item => (
                    <button key={item.id} type="button"
                        aria-current={item.id === view ? "page" : undefined}
                        onClick={() => setView(item.id as ViewId)}>
                        {item.icon}
                        <span>{item.label}</span>
                    </button>
                ))}
            </div>
            <button type="button" onClick={onSignOut}>Sign out</button>
        </nav>
    );
}
