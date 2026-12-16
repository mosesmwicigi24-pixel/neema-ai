import SwiftUI
import NeemaCore

private let Green = Palette.moss600

/// The tab and chip counts from the loaded rows, for the moment before the server's summary answers.
struct LocalBadges {
    let unread: Int, human: Int, yours: Int
    let tags: [String]
    let channels: [String: Int]
}

func localBadges<S: Sequence>(_ all: S, me: String?) -> LocalBadges where S.Element == Conversation {
    var unread = 0, human = 0, yours = 0
    var tags = Set<String>()
    // The chips sum unread MESSAGES; the Unread tab counts conversations.
    var channels: [String: Int] = [:]
    for c in all {
        if c.unread > 0 {
            unread += 1
            channels["all", default: 0] += c.unread
            channels[c.channel, default: 0] += c.unread
        }
        if c.interceptMode == "human" { human += 1; if c.assignedAgentId == me { yours += 1 } }
        tags.formUnion(c.tags)
    }
    return LocalBadges(unread: unread, human: human, yours: yours, tags: tags.sorted(), channels: channels)
}

/// Tabs that share a row: each keeps its whole label, spare room is shared out (`fitWidths`).
struct FitRowLayout: Layout {
    var room: CGFloat
    var spacing: CGFloat = 4

    private func widths(_ subviews: Subviews) -> [CGFloat] {
        let natural = subviews.map { Int($0.sizeThatFits(.unspecified).width.rounded(.up)) }
        let usable = Int(room) - Int(spacing) * max(0, natural.count - 1)
        return fitWidths(natural, room: max(0, usable)).map { CGFloat($0) }
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let w = widths(subviews)
        let h = subviews.map { $0.sizeThatFits(.unspecified).height }.max() ?? 0
        let total = w.reduce(0, +) + spacing * CGFloat(max(0, subviews.count - 1))
        return CGSize(width: max(total, room), height: h)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let w = widths(subviews)
        var x = bounds.minX
        for (i, s) in subviews.enumerated() {
            s.place(at: CGPoint(x: x, y: bounds.midY), anchor: .leading, proposal: ProposedViewSize(width: w[i], height: bounds.height))
            x += w[i] + spacing
        }
    }
}

/// The Sunrise inbox list with one row per person. The phone keeps its channel
/// tabs below the list; wider layouts keep the filters under the masthead.
struct ConversationListView: View {
    @ObservedObject var model: InboxScreenModel
    let perms: InboxPerms
    var onActivity: ((String) -> Void)? = nil
    var onAssign: ((String) -> Void)? = nil

    private struct QueueReview: Identifiable {
        let conversation: Conversation
        enum Kind { case purchases, handoff, delivery }
        let kind: Kind
        var id: String { conversation.id }
    }
    @State private var review: QueueReview?
    @EnvironmentObject private var app: AppModel
    @Environment(\.neema) private var c
    @Environment(\.horizontalSizeClass) private var sizeClass
    @Environment(\.paymentDesk) private var desk
    @Environment(\.mobileInboxSearch) private var mobileInboxSearch
    @FocusState private var searchFocused: Bool
    @State private var localSearchOpen = false
    @State private var folded = false
    @State private var lastOffset: CGFloat = 0

    private var vm: InboxViewModel { model.vm }
    private var compact: Bool { mobileInboxSearch != nil }
    private var searchOpen: Bool {
        get { mobileInboxSearch?.wrappedValue ?? localSearchOpen }
        nonmutating set {
            if let mobileInboxSearch { mobileInboxSearch.wrappedValue = newValue }
            else { localSearchOpen = newValue }
        }
    }

    /// Alt+Down / Alt+Up on Android, Cmd+] / Cmd+[ here: the next / previous row of the list opens (`stepThrough`).
    private func walk(_ forward: Bool) {
        let ids = model.rows.map { $0.rep.id }
        let current = model.thread.activeId.isEmpty ? nil : model.thread.activeId
        if let next = stepThrough(ids, current: current, forward: forward) { vm.select(next) }
    }

    /// The hardware-keyboard shortcuts of the inbox (Shortcuts.swift `appShortcut`): invisible buttons fire wherever focus is.
    private var keyShortcuts: some View {
        Group {
            KeyButton("f") { focusSearch() }
            KeyButton("k") { focusSearch() }
            KeyButton("]") { walk(true) }
            KeyButton("[") { walk(false) }
        }
    }

    private func focusSearch() {
        if compact && !searchOpen { vm.beginPhoneSearch() }
        searchOpen = true
        searchFocused = true
    }

    /// Inbox AND order access (page.tsx canSeePayments): Repeat, Pending and Paid.
    private var canSeePayments: Bool { app.can("view_conversations") && app.can("view_orders") }

    var body: some View {
        let s = SunriseTheme.of(dark: c.isDark, phone: compact || sizeClass != .regular)
        let inbox = model.inbox
        let listUi = model.list
        let rows = model.rows
        let summary = inbox.summary
        let f = inbox.filters
        let me = perms.me
        // Badges are counted by the SERVER over every conversation; fallbacks only before it answers.
        let fallback = summary == nil ? localBadges(inbox.cache.values, me: me) : nil
        let allTags = summary?.tags ?? fallback?.tags ?? []
        let heldIds = vm.selectedHeldIds()
        let queues = Sunrise.visibleQueues(canSeePayments: canSeePayments, deskAvailable: desk != nil, includeMine: compact)
        let openDesk: String? = (!listUi.desk.isEmpty && desk != nil && canSeePayments) ? listUi.desk : nil
        let queue = openDesk ?? (compact && f.owner == "yours" ? Sunrise.MINE.key : Sunrise.queueOf(f))
        let searchShown = searchOpen || !listUi.search.isEmpty
        let caption: String? = openDesk == nil && queue == "attention"
            ? (summary?.attention == nil ? "Waiting for inbox data…" : "Unread requests for help and due follow-ups") : nil
        let health: String? = !inbox.loadError ? nil
            : (inbox.errorText?.hasPrefix("No connection") == true ? "Offline" : "Couldn’t refresh chats") + (rows.isEmpty ? "" : " · Showing saved chats")

        let canFold = s.phone && !compact && openDesk == nil && !listUi.selectMode && !listUi.showFilters && !searchShown
        let channels = SunriseChannels(active: f.channel, unread: { id in
            (summary?.unreadChats ?? summary?.unreadMessages)?[id] ?? fallback?.channels[id] ?? 0
        }, s: s) { vm.setChannel($0) }
        let controls = bands(s, queues: queues, queue: queue, openDesk: openDesk, f: f, summary: summary,
                             channels: channels, allTags: allTags, searchShown: searchShown, rows: rows)

        VStack(spacing: 0) {
            keyShortcuts.frame(width: 0, height: 0)
            if compact && searchOpen {
                phoneSearch(s, channel: f.channel)
            } else if compact {
                controls
                Hairline(color: s.line)
            } else if !s.phone {
                SunriseMast(title: openDesk != nil ? "Payment review" : "Inbox", live: summary?.human, s: s) { controls }
                Hairline(color: s.line)
            } else if openDesk != nil {
                controls
                Hairline(color: s.line)
            }
            if let h = health, !rows.isEmpty { SunriseHealth(text: h) { vm.refresh() } }
            if let d = openDesk, let desk = desk {
                desk.content(d == "paid").frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                if !s.phone, let cap = caption { SunriseCaption(text: cap, s: s) }
                list(s, rows: rows, me: me, listUi: listUi, f: f, canFold: canFold, queue: queue) {
                    VStack(spacing: 0) {
                        controls
                        if let cap = caption { SunriseCaption(text: cap, s: s) }
                        Hairline(color: s.line)
                    }
                    .background(s.paper)
                }
                if listUi.selectMode { bulkBar(listUi: listUi, heldIds: heldIds) }
            }
            if compact && !searchOpen && !listUi.selectMode {
                VStack(spacing: 0) {
                    Hairline(color: s.line)
                    HStack(spacing: 6) {
                        channels
                        moreMenu(s, filtersOpen: listUi.showFilters)
                    }
                    .padding(.horizontal, 16).padding(.top, 6).padding(.bottom, 2)
                }
                .background((s.dark ? s.surfaceControls : s.paper).ignoresSafeArea(edges: .bottom))
            }
        }
        .background(s.paper)
        .sheet(item: $review) { item in
            if item.kind == .purchases && canSeePayments {
                PurchaseHistoryReview(conversation: item.conversation, vm: vm) { review = nil }
            } else if item.kind == .handoff, let current = model.inbox.cache[item.id], permitsHandoff(current) {
                handoffReview(current)
            } else if item.kind == .delivery, perms.canHandle {
                DeliveryRequestReview(conversation: item.conversation, close: { review = nil }) { text in
                    review = nil
                    vm.select(item.id)
                    vm.useAsReply(text)
                }
            } else {
                InboxQueueSheet(title: "Conversation changed", subtitle: "Return to the Inbox to review the latest state.") {
                    Button("Done") { review = nil }
                }
            }
        }
        .onChange(of: canSeePayments) { _, allowed in if !allowed && review?.kind == .purchases { review = nil } }
        .onAppear {
            // A filter restored from the wider inbox must have a visible way to clear it.
            let handler = Sunrise.handlerOf(f)
            if compact && ["ai", "team", "waiting"].contains(handler) { vm.setHandler(handler) }
        }
        .onChange(of: [queue, f.channel, f.owner]) { _, _ in folded = false }
        .onChange(of: canFold) { _, value in if !value { folded = false } }
        .onChange(of: searchOpen) { _, v in if v { searchFocused = true } }
        .onChange(of: canSeePayments) { _, _ in
            let requestedQueue = listUi.desk.isEmpty ? queue : listUi.desk
            if !queues.contains(where: { $0.key == requestedQueue }) {
                vm.chooseQueue("all", preservingChannel: compact)
            }
        }
    }

    @ViewBuilder
    private func bands(_ s: SunriseColors, queues: [SunriseQueue], queue: String, openDesk: String?, f: InboxQuery,
                       summary: InboxSummary?, channels: SunriseChannels, allTags: [String], searchShown: Bool, rows: [RowGroup]) -> some View {
        let listUi = model.list
        let queueTabs = SunriseQueueTabs(queues: queues, active: queue, counts: { sunriseQueueCount($0, summary, desk) }, s: s) { q in
            vm.chooseQueue(q, preservingChannel: compact)
            searchOpen = false
        }
        VStack(spacing: 0) {
            HStack(spacing: 4) {
                if compact {
                    ViewThatFits(in: .horizontal) {
                        queueTabs
                        ScrollView(.horizontal) {
                            queueTabs.fixedSize(horizontal: true, vertical: false)
                        }
                        .scrollIndicators(.hidden)
                    }
                } else {
                    queueTabs
                }
            }
            .padding(.horizontal, s.phone ? 16 : 0).padding(.top, s.phone ? 6 : 0).padding(.bottom, 4)
            if openDesk == nil {
                VStack(spacing: 0) {
                    if !compact { channels }
                    if listUi.selectMode {
                        HStack(spacing: 0) {
                            Text("\(listUi.selected.count) selected").font(NeemaFont.manrope(ChatType.text, .semibold)).foregroundColor(c.text)
                            Spacer()
                            Button { vm.selectAllOrClear() } label: {
                                Text(listUi.selected.count == rows.count && !rows.isEmpty ? "Clear" : "Select all")
                                    .font(NeemaFont.manrope(ChatType.text, .medium)).foregroundColor(c.isDark ? Palette.moss600 : Palette.moss700).padding(8)
                            }
                            .buttonStyle(.plain)
                            Button { vm.exitSelect() } label: {
                                Text("Cancel").font(NeemaFont.manrope(ChatType.text, .medium)).foregroundColor(c.muted).padding(8)
                            }
                            .buttonStyle(.plain)
                        }
                        .frame(minHeight: 38).padding(.bottom, 4)
                    } else {
                        if !compact {
                            SunriseToolbar(
                                handler: Sunrise.handlerOf(f), searchOpen: searchShown, filtersOpen: listUi.showFilters, s: s,
                                onHandler: { vm.setHandler($0) },
                                onSearch: { if searchShown { searchFocused = true } else { searchOpen = true } },
                                onSelect: { vm.enterSelect() }, onFilters: { vm.toggleFilters() }
                            )
                        }
                        if searchShown && !compact {
                            SunriseSearchField(value: listUi.search, s: s, focused: $searchFocused, onChange: { vm.setSearch($0) }) {
                                vm.setSearch(""); searchOpen = false; searchFocused = false
                            }
                            .onAppear { if searchOpen { searchFocused = true } }
                        }
                    }
                    // ── Extra filters: tags, then human / paused ──
                    if listUi.showFilters {
                        Spacer().frame(height: 8)
                        if compact {
                            FlowLayout(spacing: 6, lineSpacing: 6) {
                                ForEach(["ai", "yours", "team", "waiting"], id: \.self) { key in
                                    let name = key == "ai" ? "Neema" : key == "yours" ? "Me" : key == "waiting" ? "Wait" : "Team"
                                    FilterPill(label: name, active: Sunrise.handlerOf(f) == key) { vm.setHandler(key) }
                                }
                            }
                        }
                        if !allTags.isEmpty {
                            FlowLayout(spacing: 6, lineSpacing: 6) {
                                FilterPill(label: "All tags", active: f.tag == nil) { vm.setTag(nil) }
                                ForEach(allTags, id: \.self) { tag in
                                    FilterPill(label: tag, active: f.tag == tag) { vm.setTag(f.tag == tag ? nil : tag) }
                                }
                            }
                            Spacer().frame(height: 6)
                        }
                        FlowLayout(spacing: 6, lineSpacing: 6) {
                            ForEach(["all", "human", "paused"], id: \.self) { m in
                                FilterPill(label: m.prefix(1).uppercased() + m.dropFirst(), active: f.mode == m && f.owner == "all") { vm.setExtraMode(m) }
                            }
                        }
                        Spacer().frame(height: 8)
                    }
                }
                .padding(.horizontal, s.phone ? 16 : 2).padding(.bottom, s.phone ? 5 : 0)
            }
        }
        .background(s.phone ? s.surfaceControls : Color.clear)
    }

    private func permitsHandoff(_ conversation: Conversation) -> Bool {
        perms.canHandle && (conversation.interceptMode == "ai" ||
            (conversation.interceptMode == "human" && (conversation.assignedAgentId == nil ||
                conversation.assignedAgentId != perms.me)))
    }

    private func handoffReview(_ conversation: Conversation) -> some View {
        let held = conversation.interceptMode == "human" && conversation.assignedAgentId != nil
        let claim = !held || app.currentAgent?.isSuperuser == true
        return InboxQueueSheet(title: "Review handoff", subtitle: Inbox.inboxName(conversation)) {
            Text(conversation.lastMessagePreview ?? "No messages yet")
            Text(claim ? "You’ll handle this conversation. Automated replies will pause." : "Ask the assigned teammate to hand over this conversation.")
            HStack {
                Button("Cancel") { review = nil }
                Spacer()
                Button(claim ? (held ? "Take over" : "Pick up") : "Ask for handoff") {
                    review = nil
                    if claim { vm.intercept(conversation.id) }
                    else { vm.askHandover(conversation.id) }
                }
                .buttonStyle(.borderedProminent)
                .disabled(!model.thread.busyFor(conversation.id).isEmpty)
            }
        }
    }

    private func phoneSearch(_ s: SunriseColors, channel: String) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                Text("Search conversations").font(NeemaFont.manrope(21, .extrabold)).foregroundColor(s.ink)
                Spacer(minLength: 0)
                Button("Close") { vm.closePhoneSearch(); searchOpen = false; searchFocused = false }
                    .font(NeemaFont.manrope(13, .bold)).foregroundColor(s.ink)
                    .padding(.horizontal, 14).frame(minHeight: 44)
                    .background(s.paper, in: RoundedRectangle(cornerRadius: 10))
                    .accessibilityIdentifier("inbox.close-search")
            }
            .padding(.horizontal, 20).padding(.vertical, 10)
            .background(LinearGradient(colors: [s.paper, s.accentSurface], startPoint: .leading, endPoint: .trailing))
            VStack(alignment: .leading, spacing: 12) {
                HStack {
                    Text("Searching in").font(NeemaFont.manrope(13)).foregroundColor(s.mutedInk)
                    Text(channel == "all" ? "All channels" : channel.capitalized)
                        .font(NeemaFont.manrope(11)).foregroundColor(s.ink).padding(.horizontal, 8).padding(.vertical, 5)
                        .background(s.subtle, in: Capsule())
                    if channel != "all" {
                        Button("Search all channels") { vm.searchAllPhoneChannels() }
                            .font(NeemaFont.manrope(12, .semibold)).foregroundColor(s.teal)
                    }
                }
                SunriseSearchField(value: model.list.search, s: s, focused: $searchFocused, onChange: { vm.setSearch($0) }) {
                    vm.setSearch("")
                }
            }
            .padding(.horizontal, 20).padding(.vertical, 14)
            Hairline(color: s.line)
            if model.list.search.isEmpty {
                VStack(spacing: 5) {
                    Text("Find a conversation").font(NeemaFont.manrope(16, .extrabold)).foregroundColor(s.ink)
                    Text("Search by name in this channel.").font(NeemaFont.manrope(13)).foregroundColor(s.mutedInk)
                }
                .frame(maxWidth: .infinity).padding(.top, 32).padding(.bottom, 12)
            }
        }
        .background(s.paper)
        .onAppear { searchFocused = true }
    }

    private func moreMenu(_ s: SunriseColors, filtersOpen: Bool) -> some View {
        Menu {
            if model.list.desk.isEmpty {
                Button { vm.enterSelect() } label: { Label("Select", systemImage: "checklist") }
            }
            Button {
                if !model.list.desk.isEmpty { vm.chooseQueue("all", preservingChannel: true) }
                vm.toggleFilters()
            } label: {
                Label(filtersOpen ? "Hide filters" : "Filter", systemImage: "line.3.horizontal.decrease")
            }
        } label: {
            WebIcon(glyph: WebIcons.more, size: 18).foregroundColor(s.ink)
                .frame(width: 34, height: 34)
                .background(RoundedRectangle(cornerRadius: 11, style: .continuous).fill(s.paper))
                .overlay(RoundedRectangle(cornerRadius: 11, style: .continuous).stroke(s.outline))
                .frame(width: 44, height: 44)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("More inbox options")
    }

    private func list<Controls: View>(_ s: SunriseColors, rows: [RowGroup], me: String?, listUi: ListUi,
                                      f: InboxQuery, canFold: Bool, queue: String, @ViewBuilder controls: () -> Controls) -> some View {
        let inbox = model.inbox
        return ScrollView {
            VStack(spacing: 0) {
                // Keep the offset probe outside the lazy rows so it survives a long scroll.
                GeometryReader { g in
                    Color.clear.preference(key: InboxScrollOffset.self, value: g.frame(in: .named("inboxList")).minY)
                }
                .frame(height: 0)
                LazyVStack(spacing: 0, pinnedViews: s.phone && !(canFold && folded) ? [.sectionHeaders] : []) {
                    Section {
                        if s.phone && !(compact && searchOpen) { SunriseInboxTitle(channel: f.channel, s: s, prominent: compact) }
                        if rows.isEmpty && !(compact && searchOpen && listUi.search.isEmpty) {
                            VStack(spacing: 4) {
                                if inbox.loading {
                                    // A filter's first page is on its way — "none found" would be a claim the server has not made yet.
                                    EmptyText(text: "Loading…")
                                } else if inbox.loadError {
                                    HStack(spacing: 0) {
                                        EmptyText(text: "Couldn't load — ")
                                        Button { vm.refresh() } label: { Text("Retry").font(NeemaFont.manrope(ChatType.text, .medium)).foregroundColor(Palette.moss600).padding(.horizontal, 4).padding(.vertical, 2) }
                                            .accessibilityLabel("Retry loading conversations")
                                    }
                                    if let e = inbox.errorText {
                                        Text(e).font(NeemaFont.manrope(ChatType.text)).foregroundColor(Palette.sage400).multilineTextAlignment(.center).padding(.horizontal, 24)
                                    }
                                } else if !inbox.freshLoaded {
                                    EmptyText(text: "Loading…")
                                } else if !f.q.trimmingCharacters(in: .whitespaces).isEmpty {
                                    // An empty list under a search says why, and how to undo it.
                                    EmptyText(text: "No chats match “\(f.q.trimmingCharacters(in: .whitespaces))”")
                                    Button { vm.setSearch(""); searchOpen = false } label: {
                                        Text("Clear search").font(NeemaFont.manrope(ChatType.text, .medium)).foregroundColor(Palette.moss700)
                                            .padding(.horizontal, 12).padding(.vertical, 6)
                                            .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(Color(hex: 0xEEF5E8)))
                                    }
                                    .buttonStyle(.plain).padding(.top, 8)
                                } else {
                                    EmptyText(text: "No conversations found")
                                }
                            }
                            .frame(maxWidth: .infinity).padding(.vertical, 64)
                        }
                        ForEach(Array((compact && searchOpen && listUi.search.trimmingCharacters(in: .whitespaces).isEmpty ? [] : rows).enumerated()), id: \.element.key) { i, g in
                            // The ACTIVE conversation is whichever sibling is open.
                            let act = !model.thread.activeId.isEmpty && g.siblings.contains { $0.id == model.thread.activeId } ? model.thread.activeId : ""
                            let claimed = canSeePayments && (desk?.claims.isDisjoint(with: g.siblings.map { $0.id }) == false)
                            SunriseRowView(
                                g: g, activeId: act, me: me, selectMode: listUi.selectMode, picked: listUi.selected.contains(g.key), claimed: claimed,
                                s: s, first: i == 0,
                                onOpen: { id in vm.select(id) }, onToggle: { vm.toggleRow(g.key) }, onHold: { vm.enterSelect(g.key) }
                            )
                            if !listUi.selectMode && !searchOpen && (queue == "attention" || queue == "returning") {
                                let row = g.siblings.first { $0.id == act } ?? g.rep
                                let count = g.siblings.map(\.ordersCount).max() ?? 0
                                let heldByOther = row.interceptMode == "human" && row.assignedAgentId != nil && row.assignedAgentId != perms.me
                                FlowLayout(spacing: 12, lineSpacing: 4) {
                                    if queue == "returning", canSeePayments, count > 0 {
                                        Button("\(count) completed \(count == 1 ? "purchase" : "purchases")") {
                                            review = QueueReview(conversation: row, kind: .purchases)
                                        }
                                    }
                                    if queue == "attention" {
                                        if permitsHandoff(row) {
                                            Button("Review handoff") { review = QueueReview(conversation: row, kind: .handoff) }
                                        }
                                        if (!heldByOther || app.currentAgent?.isSuperuser == true), threadControls(row, perms).transfer, let onAssign {
                                            Button("Assign to teammate") { onAssign(row.id) }
                                        }
                                        if let onActivity { Button("Activity history") { onActivity(row.id) } }
                                        if perms.canHandle {
                                            Button("Review delivery request") { review = QueueReview(conversation: row, kind: .delivery) }
                                        }
                                    }
                                }
                                .font(NeemaFont.manrope(12, .bold)).foregroundColor(s.teal)
                                .buttonStyle(.borderless)
                                .padding(.leading, 69).padding(.trailing, 16).padding(.bottom, 8)
                                .frame(maxWidth: .infinity, alignment: .leading)
                            }
                            Color.clear.frame(height: 0).onAppear {
                                if i >= rows.count - 6 && inbox.hasMore && !inbox.loadingMore && !inbox.moreError { vm.loadMore() }
                            }
                        }
                        if !(compact && searchOpen && listUi.search.isEmpty) && !rows.isEmpty && (inbox.loadingMore || inbox.hasMore) {
                            Group {
                                if inbox.loadingMore {
                                    Text("Loading more…").font(NeemaFont.manrope(ChatType.text)).foregroundColor(Palette.sage300)
                                } else if inbox.moreError {
                                    Button { vm.loadMore(force: true) } label: { Text("Couldn’t load more · Retry").font(NeemaFont.manrope(ChatType.text)).foregroundColor(Palette.moss600) }
                                } else {
                                    Button { vm.loadMore() } label: { Text("Load more conversations").font(NeemaFont.manrope(ChatType.text)).foregroundColor(Palette.moss600) }
                                }
                            }
                            .frame(maxWidth: .infinity).padding(.vertical, 16)
                            // Also tops up a page that doesn't fill the pane (nothing to scroll).
                            .onAppear { if inbox.hasMore && !inbox.loadingMore && !inbox.moreError { vm.loadMore() } }
                        }
                    } header: {
                        if s.phone && !compact { controls() }
                    }
                }
            }
        }
        .coordinateSpace(name: "inboxList")
        .accessibilityIdentifier("inbox.scroll")
        .onPreferenceChange(InboxScrollOffset.self) { y in
            let top = max(0, -y)
            guard canFold else { if folded { folded = false }; lastOffset = top; return }
            if top <= 0 { folded = false; lastOffset = 0; return }
            // Ignore tiny changes of direction.
            if abs(top - lastOffset) >= 8 { folded = top > lastOffset; lastOffset = top }
        }
        .refreshable {
            vm.refresh()
            try? await Task.sleep(nanoseconds: 700_000_000)
        }
    }

    private func bulkBar(listUi: ListUi, heldIds: [String]) -> some View {
        VStack(spacing: 0) {
            Hairline(color: c.isDark ? c.border : Palette.hairline2)
            HStack(spacing: 8) {
                VStack(alignment: .leading, spacing: 1) {
                    Text(listUi.selected.isEmpty ? "Tap chats to select" : "\(listUi.selected.count) chat\(listUi.selected.count == 1 ? "" : "s") selected")
                        .font(NeemaFont.manrope(ChatType.text, .medium)).foregroundColor(c.isDark ? c.text : Palette.sageDeep)
                    if !listUi.selected.isEmpty {
                        Text(heldIds.isEmpty ? "none are human-held" : "\(heldIds.count) to hand back to Neema").font(NeemaFont.manrope(ChatType.text)).foregroundColor(c.muted)
                    }
                }
                Spacer()
                if compact {
                    Button("Mark as read") { vm.markSelectedRead() }
                        .font(NeemaFont.manrope(ChatType.text, .semibold))
                        .foregroundColor(c.isDark ? c.text : Palette.moss600)
                        .frame(minHeight: 44)
                        .disabled(listUi.bulkBusy || vm.selectedUnreadIds().isEmpty)
                }
                Button { vm.releaseSelected() } label: {
                    Text(listUi.bulkBusy ? "Releasing…" : "Release" + (heldIds.isEmpty ? "" : " \(heldIds.count)"))
                        .font(NeemaFont.manrope(ChatType.text, .semibold)).foregroundColor(.white)
                        .padding(.horizontal, 12).padding(.vertical, 4).frame(minHeight: 32)
                        .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(Palette.moss600.opacity(!listUi.bulkBusy && !heldIds.isEmpty ? 1 : 0.4)))
                }
                .disabled(listUi.bulkBusy || heldIds.isEmpty)
            }
            .padding(.horizontal, 12).padding(.vertical, 10)
            .background(c.isDark ? c.bg3 : Palette.sageStrip)
        }
    }
}

/// How far the inbox list has scrolled (its top's position in the list's own space).
private struct InboxScrollOffset: PreferenceKey {
    static var defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) { value = min(value, nextValue()) }
}

private struct EmptyText: View {
    let text: String
    @Environment(\.neema) private var c
    var body: some View { Text(text).font(NeemaFont.manrope(ChatType.text)).foregroundColor(c.isDark ? c.muted : Palette.sage300) }
}

private struct FilterPill: View {
    let label: String
    let active: Bool
    let action: () -> Void
    @Environment(\.neema) private var c
    var body: some View {
        let t = tintOf(Palette.willow100, Palette.willow600, dark: c.isDark)
        Button(action: action) {
            Text(label).font(NeemaFont.manrope(ChatType.text, .medium)).foregroundColor(active ? .white : t.fg)
                .padding(.horizontal, 10).padding(.vertical, 4)
                .background(RoundedRectangle(cornerRadius: 6, style: .continuous).fill(active ? Green : t.bg))
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(active ? .isSelected : [])
    }
}


struct InboxQueueSheet<Content: View>: View {
    let title: String
    let subtitle: String
    @ViewBuilder let content: () -> Content
    @Environment(\.neema) private var c

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                Text(title).font(NeemaFont.manrope(23, .extrabold)).accessibilityAddTraits(.isHeader)
                Text(subtitle).foregroundColor(c.muted)
                content()
            }
            .font(NeemaFont.manrope(14))
            .foregroundColor(c.text)
            .padding(20)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .background(c.bg2)
        .presentationDragIndicator(.visible)
        .presentationDetents([.medium, .large])
    }
}

private struct PurchaseHistoryReview: View {
    let conversation: Conversation
    let vm: InboxViewModel
    let close: () -> Void
    @State private var history: CustomerGlance?
    @State private var loading = true
    @State private var failed = false
    @State private var attempt = 0
    @Environment(\.neema) private var c

    var body: some View {
        InboxQueueSheet(title: "Purchase history", subtitle: Inbox.inboxName(conversation)) {
            if loading { ProgressView("Loading purchases…") }
            else if failed {
                Text("Couldn’t load purchase history.")
                Button("Retry") { attempt += 1 }
            } else if let purchases = history?.purchases {
                if purchases.isEmpty { Text("No completed purchases in Hub.") }
                ForEach(history?.collected ?? [], id: \.currency) { group in
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Total paid · " + group.currency)
                        Text(Fmt.currency(group.amount, group.currency)).font(NeemaFont.manrope(22, .bold))
                        Text("\(group.orders) paid \(group.orders == 1 ? "order" : "orders")")
                    }
                    .frame(maxWidth: .infinity, alignment: .leading).padding(12)
                    .background(SunriseInk.peach(c.isDark), in: RoundedRectangle(cornerRadius: 12))
                }
                ForEach(Array(purchases.enumerated()), id: \.offset) { _, row in
                    HStack {
                        VStack(alignment: .leading) {
                            Text(row.number ?? "Order").bold()
                            Text(deskStamp(row.at)).foregroundColor(c.muted)
                        }
                        Spacer()
                        Text(Fmt.currency(row.amount, row.currency)).bold()
                    }
                    .padding(12).background(SunriseInk.subtle(c.isDark), in: RoundedRectangle(cornerRadius: 8))
                }
            } else { Text("Verified purchase history is unavailable.") }
            Button("Done", action: close).buttonStyle(.bordered)
        }
        .task(id: attempt) {
            loading = true; failed = false
            do { history = try await vm.glance(conversation.id, purchases: true) }
            catch is CancellationError { return }
            catch { failed = true }
            loading = false
        }
    }
}

private struct DeliveryRequestReview: View {
    let conversation: Conversation
    let close: () -> Void
    let openDraft: (String) -> Void
    @State private var draft: String?

    var body: some View {
        InboxQueueSheet(title: "Review delivery request", subtitle: Inbox.inboxName(conversation)) {
            if let message = conversation.lastMessagePreview { Text(message) }
            Text("Choose the reply to draft. Delivery details are confirmed in Hub.")
            Button("Ask for split-delivery details") { draft = "Please confirm which items should go to each address, and send the delivery address and recipient contact for each shipment. We’ll check the schedule and any additional cost before confirming." }
            Button("Confirm one delivery address") { draft = "Please confirm the one address and recipient contact for the whole order. We’ll check delivery and get back to you." }
            if let draft { Text(draft) }
            Button("Open reply draft") { if let draft { openDraft(draft) } }
                .buttonStyle(.borderedProminent).disabled(draft == nil)
            Button("Return to Action", action: close).buttonStyle(.bordered)
        }
    }
}
