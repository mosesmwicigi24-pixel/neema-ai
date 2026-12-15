import SwiftUI
import UIKit
import NeemaCore

private struct MobileInboxSearchKey: EnvironmentKey {
    static let defaultValue: Binding<Bool>? = nil
}

extension EnvironmentValues {
    var mobileInboxSearch: Binding<Bool>? {
        get { self[MobileInboxSearchKey.self] }
        set { self[MobileInboxSearchKey.self] = newValue }
    }
}

struct MobileInboxHeader: View {
    @ObservedObject var model: InboxScreenModel

    var body: some View {
        SunriseHeader(calls: false, inbox: model.vm, list: model.list)
    }
}

/// MobileNav.tsx's Sunrise header for the inbox (and its plain twin for Calls):
/// ☰, the Neema mark and name, the live count, the botanical accent, then the
/// bell and the theme switch as rounded tiles — the light and dark Figma layouts
/// (#460). Android `SunriseHeader`.
struct SunriseHeader: View {
    let calls: Bool
    var inbox: InboxViewModel? = nil
    var list: ListUi? = nil
    @EnvironmentObject private var app: AppModel
    @Environment(\.mobileInboxSearch) private var searchOpen
    @FocusState private var searchFocused: Bool

    var body: some View {
        let s = SunriseTheme.of(dark: app.dark, phone: true)
        let narrow = UIScreen.main.bounds.width <= 360
        VStack(spacing: 0) {
            HStack(spacing: inbox == nil ? 8 : 3) {
                tile(WebIcons.menu, "Open navigation menu", s, size: 34, bordered: true) { app.drawerOpen = true }
                if let inbox, let list, list.desk.isEmpty, !list.selectMode,
                   searchOpen?.wrappedValue == true || !list.search.isEmpty {
                    SunriseSearchField(value: list.search, s: s, focused: $searchFocused, onChange: { inbox.setSearch($0) }) {
                        inbox.setSearch("")
                        searchOpen?.wrappedValue = false
                        searchFocused = false
                    }
                    .onAppear { searchFocused = searchOpen?.wrappedValue == true }
                    .onChange(of: searchOpen?.wrappedValue) { _, open in
                        if open == true { searchFocused = true }
                    }
                    moreMenu(s, inbox: inbox, filtersOpen: list.showFilters)
                } else {
                    headerContents(s, narrow: narrow)
                }
            }
            .padding(.horizontal, inbox != nil ? 8 : (calls ? 20 : (narrow ? 10 : 16)))
            .frame(height: calls ? 54 : 64)
            if calls { Hairline(color: s.line) }
        }
        .background(background(s).ignoresSafeArea(edges: .top))
    }

    @ViewBuilder private func headerContents(_ s: SunriseColors, narrow: Bool) -> some View {
        if inbox != nil {
            ViewThatFits(in: .horizontal) {
                brand(s, showLive: true)
                brand(s, showLive: false)
                brandMark(size: 28).accessibilityLabel("Neema")
            }
        } else {
            brand(s, showLive: !calls)
        }
        Spacer(minLength: 0)
        if !app.connected && app.online {
            Circle().fill(Palette.amber600).frame(width: 8, height: 8).accessibilityLabel("Reconnecting to live updates")
        }
        if inbox == nil && !calls && !narrow {
            Image("InboxBotanicalAccent").resizable().scaledToFit().frame(width: 30, height: 33)
                .accessibilityHidden(true)
        }
        if let inbox, let list, list.desk.isEmpty, !list.selectMode {
            tile(WebIcons.search, "Search chats", s, size: 33, bordered: s.dark) { searchOpen?.wrappedValue = true }
            moreMenu(s, inbox: inbox, filtersOpen: list.showFilters)
        }
        ZStack(alignment: .topTrailing) {
            tile(WebIcons.bell, app.unreadBell > 0 ? "Notifications, \(app.unreadBell) unread" : "Notifications", s, size: 33, bordered: s.dark) { app.bellOpen = true }
            if app.unreadBell > 0 {
                Text(app.unreadBell > 9 ? "9+" : String(app.unreadBell)).font(NeemaFont.capped(10, .semibold, maxScale: 1.2)).foregroundColor(.white)
                    .padding(.horizontal, 4).frame(minWidth: 16, minHeight: 16)
                    .background(Capsule().fill(Palette.red500))
                    .offset(x: 4, y: -4)
                    .accessibilityHidden(true)
            }
        }
        tile(app.dark ? WebIcons.sun : WebIcons.moon, app.dark ? "Switch to light mode" : "Switch to dark mode", s, size: 33, bordered: s.dark) { app.setDark(!app.dark) }
    }

    private func moreMenu(_ s: SunriseColors, inbox: InboxViewModel, filtersOpen: Bool) -> some View {
        Menu {
            Button { inbox.enterSelect() } label: { Label("Select chats", systemImage: "checklist") }
            Button { inbox.toggleFilters() } label: {
                Label(filtersOpen ? "Hide filters" : "Filters", systemImage: "line.3.horizontal.decrease")
            }
        } label: {
            tileFace(WebIcons.more, s, size: 33, bordered: s.dark)
        }
        .buttonStyle(.plain)
        .accessibilityLabel("More inbox options")
    }

    private func brand(_ s: SunriseColors, showLive: Bool) -> some View {
        HStack(spacing: inbox == nil ? 8 : 5) {
            brandMark(size: inbox == nil ? 32 : 28).accessibilityHidden(true)
            Text("Neema").font(NeemaFont.capped(18, .bold, maxScale: 1.3)).tracking(-0.45).foregroundColor(s.ink).lineLimit(1)
                .accessibilityAddTraits(.isHeader)
            if showLive { SunriseLivePill(n: app.inboxHuman, s: s, phone: true) }
        }
        .fixedSize(horizontal: true, vertical: false)
    }

    private func brandMark(size: CGFloat) -> some View {
        Image("InboxBrand").resizable().scaledToFit().frame(width: size, height: size)
            .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
    }

    private func background(_ s: SunriseColors) -> LinearGradient {
        if calls { return LinearGradient(colors: [s.paper, s.paper], startPoint: .leading, endPoint: .trailing) }
        return s.dark
            ? LinearGradient(stops: [.init(color: Color(hex: 0x1B232F), location: 0), .init(color: Color(hex: 0x212A37), location: 0.52),
                                     .init(color: Color(hex: 0x302A27), location: 1)], startPoint: .leading, endPoint: .trailing)
            : LinearGradient(stops: [.init(color: Color(hex: 0xFFFEF9), location: 0), .init(color: Color(hex: 0xFBF7EB), location: 0.52),
                                     .init(color: Color(hex: 0xF5E5C9), location: 1)], startPoint: .leading, endPoint: .trailing)
    }

    private func tile(_ glyph: WebGlyph, _ label: String, _ s: SunriseColors, size: CGFloat, bordered: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            tileFace(glyph, s, size: size, bordered: bordered)
        }
        .buttonStyle(.plain)
        .accessibilityLabel(label)
    }

    private func tileFace(_ glyph: WebGlyph, _ s: SunriseColors, size: CGFloat, bordered: Bool) -> some View {
        WebIcon(glyph: glyph, size: 18).foregroundColor(s.ink)
            .frame(width: size, height: size)
            .background(RoundedRectangle(cornerRadius: 11, style: .continuous).fill(calls ? Color.clear : (s.dark ? s.subtle : s.paper)))
            .overlay(RoundedRectangle(cornerRadius: 11, style: .continuous).stroke(!calls && bordered ? s.outline : Color.clear))
            .frame(minWidth: 44, minHeight: 44)
            .contentShape(Rectangle())
    }
}

/// The workspace dock (MobileNav.tsx `inboxDock`): the active view's icon in a soft
/// amber capsule over an amber label, counts in a quiet grey pill.
struct SunriseDock: View {
    @EnvironmentObject private var app: AppModel

    var body: some View {
        let s = SunriseTheme.of(dark: app.dark, phone: true)
        let items = Array(app.navItems.prefix(4))
        let moreActive = app.navItems.dropFirst(4).contains { $0.view == app.view }
        VStack(spacing: 0) {
            Hairline(color: s.line)
            HStack(spacing: 3) {
                ForEach(items, id: \.view) { item in
                    tab(WebIcons.icon(for: item.view), item.view.label, item.badge, item.view == app.view, s) { app.navigate(item.view) }
                }
                tab(WebIcons.more, "More", 0, moreActive, s) { app.drawerOpen = true }
            }
            .padding(.horizontal, 12).padding(.bottom, 11)
        }
        .background((s.dark ? s.surfaceControls : s.paper).ignoresSafeArea(edges: .bottom))
    }

    private func tab(_ glyph: WebGlyph, _ label: String, _ badge: Int, _ active: Bool, _ s: SunriseColors, action: @escaping () -> Void) -> some View {
        let tint = active ? s.amber : s.mutedInk
        return Button(action: action) {
            VStack(spacing: 1) {
                ZStack(alignment: .topTrailing) {
                    WebIcon(glyph: glyph, size: 18).foregroundColor(tint)
                        .frame(width: 45, height: 27)
                        .background(Capsule().fill(active ? s.accentSurface : Color.clear))
                        .overlay(Capsule().stroke(active && s.dark ? s.accentOutline : Color.clear))
                    if badge > 0 {
                        Text(badge > 99 ? "99+" : String(badge)).font(NeemaFont.fixed(10, .bold)).foregroundColor(s.ink)
                            .padding(.horizontal, 4).frame(minHeight: 13)
                            .background(Capsule().fill(s.subtle))
                            .offset(x: 6, y: -3)
                    }
                }
                Text(label).font(NeemaFont.capped(10, active ? .semibold : .medium, maxScale: 1.3)).foregroundColor(tint).lineLimit(1)
            }
            .padding(.top, 7).padding(.bottom, 8)
            .frame(maxWidth: .infinity, minHeight: 58)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(badge > 0 ? "\(label), \(badge) new" : label)
        .accessibilityAddTraits(active ? AccessibilityTraits.isSelected : AccessibilityTraits())
    }
}
