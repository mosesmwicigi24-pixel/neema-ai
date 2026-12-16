import SwiftUI
import NeemaCore

// ═══════════════════════════ Thread pane ═══════════════════════════

/// What the message rows can ask of the screen.
struct ThreadCallbacks {
    let onView: (Viewer) -> Void
    let onRecover: (String, @escaping @MainActor (Recovery) -> Void) -> Void
    let onReply: (ThreadMsg) -> Void
    let fetchVideo: (String, String?) async -> String?
    let onRetry: () -> Void
    let onLoadOlder: () -> Void
    /// A "Not sent" bubble: send it again / take the words back to edit.
    let onRetrySend: (String) -> Void
    let onEditFailed: (String) -> Void
    /// A call card's "Use as reply": the AI's follow-up into the composer (never sent by itself).
    let onUseAsReply: (String) -> Void
    /// A comment card whose stored picture expired (or never came): the post's picture now.
    var fetchPostMedia: (String, String?) async -> PostMedia? = { _, _ in nil }
    /// A private reply's "Open Messenger thread".
    var onOpenMessenger: (String) -> Void = { _ in }
}

struct ActivityChatSource: Equatable {
    let id: String
    let at: String
    let messageId: String?
    private let request = UUID()
}

struct ThreadPaneView: View {
    @ObservedObject var model: InboxScreenModel
    let conv: Conversation
    let perms: InboxPerms
    let wide: Bool
    let roomy: Bool
    /// The thread has room for its actions beside the badges (no second row of buttons).
    let roomyHeader: Bool
    let brokenVideos: Set<String>
    let onView: (Viewer) -> Void
    let onProfile: (() -> Void)?
    let onActivity: (() -> Void)?
    var activitySource: ActivityChatSource? = nil
    var workspaceHold: WorkspaceHold? = nil
    let onAsk: () -> Void
    let onAnswer: () -> Void
    let onInvite: () -> Void
    @EnvironmentObject private var app: AppModel
    @Environment(\.neema) private var c
    @Environment(\.openURL) private var openURL
    @State private var glance: GlanceState = .idle
    @State private var glanceRetry = 0

    private var vm: InboxViewModel { model.vm }

    /// The header's three buttons (web #458): Note, then the one hand-off control.
    private func headerControls(_ can: ThreadControls) -> [HeaderControl] {
        var out: [HeaderControl] = []
        if can.note { out.append(HeaderControl(label: "Note", tone: .note, busyKey: nil) { vm.showNote(true) }) }
        if can.intercept { out.append(HeaderControl(label: "Intercept", tone: .intercept, busyKey: "intercept") { vm.intercept(conv.id) }) }
        if can.release { out.append(HeaderControl(label: "Release", tone: .release, busyKey: "release") { vm.release(conv.id) }) }
        return out
    }

    /// More: the actions used least (ConversationsView.tsx's thread menu, in its order).
    private func menuItems(_ can: ThreadControls, invite: Bool) -> [HeaderMenuItem] {
        var menu: [HeaderMenuItem] = []
        if conv.channel != "whatsapp" {
            let label = conv.channel == "facebook" ? "Open the comment on Facebook" : conv.channel == "instagram" ? "Open on Instagram" : "Open in the Page inbox"
            menu.append(HeaderMenuItem(label: label, systemImage: "arrow.up.right.square") { vm.openOnPlatform(conv.id) { openURL($0) } })
        }
        if let p = onProfile { menu.append(HeaderMenuItem(label: "Profile", systemImage: "person", action: p)) }
        if can.pause { menu.append(HeaderMenuItem(label: "Pause", systemImage: "pause", changesState: true) { vm.pause(conv.id) }) }
        if can.resume { menu.append(HeaderMenuItem(label: "Resume", systemImage: "play", changesState: true) { vm.release(conv.id) }) }
        if can.pickUp { menu.append(HeaderMenuItem(label: "Pick up", systemImage: "hand.raised", changesState: true) { vm.intercept(conv.id) }) }
        if can.transfer { menu.append(HeaderMenuItem(label: "Hand to a colleague", systemImage: "person.2") { vm.showTransfer(true) }) }
        if can.note { menu.append(HeaderMenuItem(label: "Add internal note", systemImage: "note.text") { vm.showNote(true) }) }
        // Shortcuts to the customer panel's Ask Neema / Answer-via-Neema boxes and Invite button.
        menu.append(HeaderMenuItem(label: "Ask Neema", systemImage: "sparkles", action: onAsk))
        if perms.canHandle { menu.append(HeaderMenuItem(label: "Neema team answer", systemImage: "bubble.left", action: onAnswer)) }
        if invite { menu.append(HeaderMenuItem(label: "Invite to WhatsApp", systemImage: "plus.bubble", action: onInvite)) }
        if let a = onActivity { menu.append(HeaderMenuItem(label: "Activity log", systemImage: "clock.arrow.circlepath", action: a)) }
        if can.clearHistory { menu.append(HeaderMenuItem(label: "Clear history", danger: true) { vm.showClear(true) }) }
        return menu
    }

    var body: some View {
        let thread = model.thread
        let composer = model.composer
        let can = threadControls(conv, perms)
        let controls = headerControls(can)
        let siblings: [Conversation] = conv.personId == nil ? [conv] :
            model.inbox.cache.values.filter { $0.personId == conv.personId }
                .sorted { a, b in (Inbox.CHAN_ORDER.firstIndex(of: a.channel) ?? 99) < (Inbox.CHAN_ORDER.firstIndex(of: b.channel) ?? 99) }
        let threadLang = Inbox.threadLang(of: thread)
        let txOn = Inbox.txOn(thread, composer)
        let digits = Inbox.phoneDigits(conv) ?? ""
        // CustomerSidebar's rule: the invite exists only for a person with a real
        // 7–15-digit phone on their profile and no WhatsApp thread yet.
        let invitePhone = Inbox.inviteTarget(thread.reach, conv.id)
        let menu = menuItems(can, invite: invitePhone != nil)
        // A linked channel may hold the only saved lead stage (never another customer's).
        let identity = ThreadFacts.withLeadStage(conv, rows: Array(model.inbox.cache.values))
        // The lead score and verified purchases — for those who may see payments.
        let seePayments = app.currentAgent.map { Perms.hasAll($0, [Perms.VIEW_CONVERSATIONS, Perms.VIEW_ORDERS]) } ?? false
        let callbacks = ThreadCallbacks(
            onView: onView,
            onRecover: { id, done in vm.recoverMedia(id, onDone: done) },
            onReply: { vm.beginReplyTo($0) },
            fetchVideo: { postId, ch in try? await app.container.api.conversations.postVideo(postId: postId, channel: ch) },
            onRetry: { let id = vm.thread.value.activeId; if !id.isEmpty { vm.loadMessages(id) } },
            onLoadOlder: { vm.loadOlder() },
            onRetrySend: { vm.retrySend($0) },
            onEditFailed: { vm.editFailed($0) },
            onUseAsReply: { vm.useAsReply($0) },
            fetchPostMedia: { postId, ch in await vm.postMedia(postId, channel: ch) },
            onOpenMessenger: { vm.openMessenger($0) }
        )

        GeometryReader { g in
            VStack(spacing: 0) {
                ThreadHeader(
                    conv: identity, siblings: siblings, me: perms.me, convBusy: thread.busyFor(conv.id), wide: wide,
                    controls: controls, menu: menu,
                    // Regular agents see who holds it; admins never see the lock.
                    locked: can.locked,
                    showBack: !wide, onBack: { vm.closeThread() },
                    // A shortcut to the customer panel's Call button, which the web shows to
                    // every signed-in agent (CustomerSidebar.tsx) — so no role gate here either.
                    canCall: conv.channel == "whatsapp" && !digits.isEmpty,
                    onCall: { vm.call(waId: digits, name: conv.name) },
                    onProfile: onProfile,
                    onSwitch: { vm.select($0.id) },
                    glance: glance, onRetryGlance: { glanceRetry += 1 }
                )
                // Read 250 ms after the thread opens: quick scrolling never reads the Hub per chat.
                .task(id: "\(conv.id)|\(seePayments)|\(glanceRetry)") {
                    glance = .idle
                    guard seePayments else { return }
                    try? await Task.sleep(nanoseconds: 250_000_000)
                    if Task.isCancelled { return }
                    do {
                        let got = try await vm.glance(conv.id)
                        if !Task.isCancelled { glance = got.map { GlanceState.ready($0) } ?? GlanceState.idle }
                    } catch {
                        if !Task.isCancelled { glance = .failed }
                    }
                }
                Hairline(color: hairline(c))
                if let workspaceHold, workspaceHold.active {
                    WorkspaceWaitingCard(hold: workspaceHold)
                }
                // Read-only Hub payment evidence for this chat (#439/#446): a report or a confirmed order.
                ThreadPaymentsView(conversation: conv)
                ThreadMessagesView(
                    convId: conv.id, channel: conv.channel,
                    messages: thread.messages[conv.id] ?? [],
                    unreadSnap: thread.unreadSnapshot[conv.id] ?? 0,
                    hasMore: thread.hasMore[conv.id] == true,
                    loading: thread.loading, error: thread.error, loadingOlder: thread.olderLoading == conv.id,
                    errorText: thread.errorText, olderError: thread.olderError == conv.id,
                    recovered: thread.recovered, brokenVideos: brokenVideos, cb: callbacks, activitySource: activitySource
                )
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                // Reply box — when the agent owns the conversation, or is admin/superuser.
                if can.composer {
                    Hairline(color: hairline(c))
                    // With the keyboard up (or at a large text size) the composer's extras — the AI
                    // draft, the quote, the window strip — scroll inside it; the text box never leaves.
                    ComposerView(model: model, window: thread.window, humanMode: true, threadLang: threadLang, txOn: txOn)
                        .frame(maxHeight: g.size.height * 0.6)
                } else if can.locked {
                    Hairline(color: hairline(c))
                    HStack(spacing: 8) {
                        Text("🔒").font(.system(size: 14))
                        (Text("Handled by ") + Text(conv.assignedAgentName ?? "another agent").bold().foregroundColor(c.isDark ? Palette.mossNight : Palette.moss600) + Text(" — ask them to release or transfer it to you"))
                            .font(NeemaFont.manrope(ChatType.text)).foregroundColor(Palette.sage400)
                    }
                    .frame(maxWidth: .infinity).padding(16)
                    .background(c.isDark ? c.bg2 : Palette.sageBanner)
                }
            }
        }
        .background(c.isDark ? c.bg : Palette.mist)
    }
}

// ═══════════════════════════ Thread list ═══════════════════════════

extension View {
    /// A list that grows upward: the scroll view and each row are flipped, so the newest row sits at the bottom
    /// and prepending older pages never moves the reader (Compose's `reverseLayout`).
    func flipped() -> some View { scaleEffect(x: 1, y: -1) }
}

struct ThreadMessagesView: View {
    let convId: String
    let channel: String?
    let messages: [ThreadMsg]
    let unreadSnap: Int
    let hasMore: Bool
    let loading: Bool
    let error: Bool
    let loadingOlder: Bool
    /// Why the thread failed to load (no connection, server down…).
    let errorText: String?
    /// The older page failed: offer a tap instead of waiting on a scroll that can't come.
    let olderError: Bool
    let recovered: [String: String]
    let brokenVideos: Set<String>
    let cb: ThreadCallbacks
    var activitySource: ActivityChatSource? = nil
    @State private var focusedRequest: ActivityChatSource?
    @Environment(\.neema) private var c

    var body: some View {
        let sorted = ThreadRows.sort(messages)
        let rows = ThreadRows.build(sorted, unreadSnap: unreadSnap)
        // A private reply shows once: under our public reply when loaded, else under the comment.
        let replyAnchors = ThreadFacts.privateReplyAnchors(sorted)
        ZStack(alignment: .top) {
            (c.isDark ? c.bg : Palette.mist).ignoresSafeArea(edges: .bottom)
            if loading && messages.isEmpty {
                ProgressView().tint(c.gold).frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if error && messages.isEmpty {
                VStack(spacing: 8) {
                    Text("Couldn't load this conversation.").font(NeemaFont.manrope(ChatType.text)).foregroundColor(Palette.amber700)
                    if let e = errorText, e != "Couldn't load this conversation." {
                        Text(e).font(NeemaFont.manrope(ChatType.text)).foregroundColor(c.muted).multilineTextAlignment(.center).padding(.horizontal, 24)
                    }
                    Button(action: cb.onRetry) {
                        Text("Try again").font(NeemaFont.manrope(ChatType.text, .medium)).foregroundColor(.white).padding(.horizontal, 16).padding(.vertical, 8)
                            .background(Capsule().fill(Palette.amber500))
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if messages.isEmpty {
                Text("No messages yet").font(NeemaFont.manrope(ChatType.text)).foregroundColor(Palette.sagePale).frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                // As WhatsApp (owner, 2026-11-20): oldest at the top, newest at the bottom,
                // and a SHORT thread starts right under the header. The list is flipped,
                // so a spacer FIRST (the visual bottom) takes the spare height; once the
                // messages fill the screen it is zero and nothing changes.
                GeometryReader { geo in
                ScrollViewReader { proxy in
                ScrollView {
                    VStack(spacing: 0) {
                    Spacer(minLength: 0)
                    LazyVStack(spacing: 8) {
                        ForEach(rows.reversed()) { row in
                            ThreadRowView(row: row, channel: channel, recovered: recovered, brokenVideos: brokenVideos, cb: cb, replyAnchors: replyAnchors)
                                .flipped().id(row.key)
                        }
                        if hasMore {
                            Group {
                                if loadingOlder {
                                    ProgressView().tint(Palette.sagePale).scaleEffect(0.8)
                                } else if olderError {
                                    Button(action: cb.onLoadOlder) {
                                        Text("Couldn't load older messages — tap to retry").font(NeemaFont.manrope(ChatType.text, .medium)).foregroundColor(Palette.amber700)
                                            .padding(.horizontal, 10).padding(.vertical, 4)
                                    }
                                    .accessibilityLabel("Retry loading older messages")
                                } else {
                                    Text("↑ scroll for older messages").font(NeemaFont.manrope(ChatType.text)).foregroundColor(Palette.stone400)
                                }
                            }
                            .frame(maxWidth: .infinity).padding(4)
                            .flipped()
                            .onAppear { if !olderError && !loadingOlder { cb.onLoadOlder() } }
                        }
                    }
                    .padding(.horizontal, 12).padding(.vertical, 12)
                    }
                    .frame(minHeight: geo.size.height)
                }
                .flipped()
                .task(id: loading ? nil : activitySource) {
                    guard !loading, let source = activitySource, source != focusedRequest,
                          let at = InboxEvidence.millis(source.at) else { return }
                    if let id = source.messageId {
                        if let row = rows.first(where: { row in
                            if row.key == id { return true }
                            if case .bubble(_, let album) = row { return album?.contains(where: { $0.id == id }) == true }
                            return false
                        }) {
                            proxy.scrollTo(row.key, anchor: .center)
                        }
                        focusedRequest = source
                        return
                    }
                    let candidate = rows.compactMap { row -> (String, Double)? in
                        guard case .bubble(let msg, _) = row,
                              let time = InboxEvidence.millis(msg.createdAt) else { return nil }
                        return (row.key, Double(abs(time - at)))
                    }.min { $0.1 < $1.1 }
                    if let candidate, candidate.1 <= 600_000 {
                        proxy.scrollTo(candidate.0, anchor: .center)
                    }
                    focusedRequest = source
                }
                }
                }
            }
            if loading && !messages.isEmpty {
                ProgressView().progressViewStyle(.linear).tint(c.gold).frame(height: 2)
            }
        }
    }
}

private struct ThreadRowView: View {
    let row: ThreadRow
    let channel: String?
    let recovered: [String: String]
    let brokenVideos: Set<String>
    let cb: ThreadCallbacks
    var replyAnchors: [String: String] = [:]
    @Environment(\.neema) private var c

    var body: some View {
        switch row {
        case .newDivider(let n):
            DividerPill(text: "\(n) new \(n == 1 ? "message" : "messages")", line: Palette.moss700.opacity(0.3), bg: Palette.willow100, fg: Palette.moss700)
        case .postHead(let ctx, _):
            HStack {
                CommentContextCard(ctx: ctx, inbound: true, channel: channel, heading: "Your post — their comments below", onView: cb.onView, fetchVideo: cb.fetchVideo, fetchPostMedia: cb.fetchPostMedia)
                    .frame(maxWidth: 420)
                Spacer(minLength: 0)
            }
            .padding(.top, 8)
        case .escalated(let msg, let reason):
            let t = tintOf(Palette.amber50, Palette.amber700, Palette.amber200, dark: c.isDark)
            let rule = c.isDark ? t.border : Palette.amber200
            VStack(spacing: 4) {
                HStack(spacing: 0) {
                    Rectangle().fill(rule).frame(height: 1)
                    HStack(spacing: 6) {
                        Circle().fill(Palette.amber400).frame(width: 6, height: 6)
                        (Text("Escalated to agent") + (msg.createdAt != nil ? Text(" · \(Fmt.timeAgo(msg.createdAt))").font(NeemaFont.manrope(ChatType.text)).foregroundColor(ink(Palette.amber600, dark: c.isDark)) : Text("")))
                            .font(NeemaFont.manrope(ChatType.text, .semibold)).foregroundColor(t.fg).multilineTextAlignment(.center)
                    }
                    .padding(.horizontal, 10).padding(.vertical, 4)
                    .background(Capsule().fill(t.bg)).overlay(Capsule().stroke(t.border))
                    .padding(.horizontal, 8)
                    Rectangle().fill(rule).frame(height: 1)
                }
                Text(reason).font(NeemaFont.manrope(ChatType.text)).foregroundColor(ink(Palette.amber600, dark: c.isDark)).multilineTextAlignment(.center).lineSpacing(2)
                    .frame(maxWidth: 360)
            }
            .padding(.vertical, 4)
        case .flag(let msg):
            DividerPill(text: "🚩 Flagged: Needs Attention" + (msg.createdAt.map { " · \(Fmt.timeAgo($0))" } ?? ""), line: Palette.red100, bg: Palette.red100, fg: Palette.red700)
        case .pill(let msg):
            let (bg, bd, fg): (Color, Color, Color) = {
                switch msg.eventKind {
                case "release": return (Palette.blue50, Palette.blue200, Palette.blue700)
                case "transfer": return (Palette.indigo50, Palette.indigo200, Palette.indigo700)
                case "approve_draft": return (Palette.green50, Palette.green200, Palette.green700)
                default: return (Palette.stone100, Palette.stone200, Palette.stone600)
                }
            }()
            DividerPill(text: msg.body + (msg.createdAt.map { " · \(Fmt.timeAgo($0))" } ?? ""), line: Palette.stone200, bg: bg, fg: fg, border: bd)
        case .note(let msg):
            let t = tintOf(Palette.amber50, Palette.amber800, Palette.amber200, dark: c.isDark)
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 6) {
                    Text("📝").font(.system(size: 10))
                    Text("INTERNAL NOTE").font(NeemaFont.manrope(ChatType.note, .semibold)).tracking(0.5).foregroundColor(ink(Palette.amber600, dark: c.isDark))
                }
                Text(msg.body).font(NeemaFont.manrope(ChatType.note)).lineSpacing(3).foregroundColor(t.fg).textSelection(.enabled)
                HStack(spacing: 4) {
                    if msg.sendState == "sending" { Image(systemName: "clock").font(.system(size: 8)).foregroundColor(Palette.amber400) }
                    Text(msg.sendState == "sending" ? "Saving…" : (msg.createdAt.map { Fmt.timeAgo($0) } ?? "")).font(NeemaFont.manrope(ChatType.note)).foregroundColor(Palette.amber400)
                }
                if msg.sendState == "failed" { FailedLine(msg: msg, color: Palette.red700, cb: cb) }
            }
            .padding(.horizontal, 12).padding(.vertical, 8)
            .frame(maxWidth: 560)
            .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(t.bg))
            .dashedBorder(t.border, radius: 12)
            .frame(maxWidth: .infinity)
        case .bubble(let msg, let album):
            MessageBubble(msg: msg, album: album, channel: channel, recovered: recovered, brokenVideos: brokenVideos, cb: cb, replyAnchors: replyAnchors)
        case .kind(let msg, let view):
            MessageKindPill(view: view, at: msg.createdAt)
        case .call(let msg):
            ThreadCallEventView(msg: msg, onUseAsReply: cb.onUseAsReply)
        }
    }
}

private struct DividerPill: View {
    let text: String
    let line: Color
    let bg: Color
    let fg: Color
    var border: Color? = nil
    @Environment(\.neema) private var c

    var body: some View {
        let t = tintOf(bg, fg, border ?? bg, dark: c.isDark)
        let rule = c.isDark ? c.border : line
        HStack(spacing: 0) {
            Rectangle().fill(rule).frame(height: 1)
            Text(text).font(NeemaFont.manrope(ChatType.text, .semibold)).foregroundColor(t.fg).lineLimit(3).multilineTextAlignment(.center)
                .padding(.horizontal, 10).padding(.vertical, 4)
                .frame(maxWidth: 280)
                .background(Capsule().fill(t.bg))
                .overlay(Capsule().stroke((border != nil || c.isDark) ? t.border : .clear))
                .padding(.horizontal, 8)
            Rectangle().fill(rule).frame(height: 1)
        }
        .padding(.vertical, 2)
    }
}

// ═══════════════════════════ Message bubble ═══════════════════════════

private struct MessageBubble: View {
    let msg: ThreadMsg
    let album: [ThreadMsg]?
    let channel: String?
    let recovered: [String: String]
    let brokenVideos: Set<String>
    let cb: ThreadCallbacks
    var replyAnchors: [String: String] = [:]
    @Environment(\.neema) private var c
    @State private var drag: CGFloat = 0

    private let threshold: CGFloat = 55

    var body: some View {
        let inbound = msg.inbound
        let bg: Color = inbound ? (c.isDark ? c.bg2 : .white) : msg.sender == "ai" ? Palette.slate800 : Palette.bubbleGreen
        let fg: Color = inbound ? (c.isDark ? c.text : Palette.ink) : msg.sender == "ai" ? .white : Palette.bubbleInk
        let mediaUrl = recovered[msg.id] ?? msg.mediaUrl
        let isMedia = msg.mediaType != nil && msg.mediaType != "note" && mediaUrl != nil
        let shape = BubbleShape(inbound: inbound)
        VStack(spacing: 2) {
            HStack(spacing: 6) {
                if inbound && drag > 8 {
                    Image(systemName: "arrowshape.turn.up.left").font(.system(size: 13)).foregroundColor(c.muted.opacity(min(1, drag / threshold)))
                }
                if !inbound { Spacer(minLength: 0) }
                VStack(alignment: inbound ? .leading : .trailing, spacing: 0) {
                    VStack(alignment: .leading, spacing: 0) {
                        if !inbound {
                            Text((msg.sender == "ai" ? "Neema" : (msg.agentName ?? "Agent")).uppercased())
                                .font(NeemaFont.manrope(ChatType.text, .medium)).tracking(0.5).foregroundColor(fg.opacity(0.7))
                                .padding(.bottom, 4).padding(.leading, isMedia ? 4 : 0)
                        }
                        if let q = msg.replyTo { QuoteStrip(q: q, inbound: inbound, fg: fg) }
                        BubbleBody(msg: msg, mediaUrl: mediaUrl, album: album, channel: channel, inbound: inbound, fg: fg, brokenVideos: brokenVideos, cb: cb)
                        if let pr = msg.privateReply, replyAnchors[pr.commentId] == msg.id {
                            PrivateCommentReplyCard(reply: pr, onOpenThread: cb.onOpenMessenger)
                        }
                        // Reading glass: the English under a foreign message (both directions).
                        if let tr = msg.translation, !tr.trimmingCharacters(in: .whitespaces).isEmpty {
                            let tc: Color = inbound ? Palette.stone500 : msg.sender == "ai" ? Color.white.opacity(0.7) : Palette.bubbleInk.opacity(0.7)
                            let line: Color = inbound ? (c.isDark ? c.border : Palette.stone200) : msg.sender == "ai" ? Color.white.opacity(0.25) : Palette.bubbleInk.opacity(0.25)
                            DashedRule(color: line).padding(.top, 6)
                            HStack(alignment: .top, spacing: 0) {
                                Text("🌐 ").font(NeemaFont.manrope(ChatType.text))
                                Text(tr).font(NeemaFont.manrope(ChatType.text)).italic().lineSpacing(3).foregroundColor(tc)
                                if let from = msg.translatedFrom {
                                    Text(" \(from.uppercased())").font(NeemaFont.manrope(ChatType.text)).tracking(0.5).foregroundColor(tc.opacity(0.6))
                                }
                            }
                            .padding(.top, 4)
                        }
                        HStack(spacing: 8) {
                            if msg.sendState == "failed" {
                                Image(systemName: "exclamationmark.circle").font(.system(size: 9)).foregroundColor(msg.sender == "ai" ? Palette.red300 : Palette.red800)
                                    .accessibilityLabel("Not sent")
                            } else if msg.id.hasPrefix("optimistic-") {
                                Image(systemName: "clock").font(.system(size: 8)).foregroundColor(fg.opacity(0.6)).accessibilityLabel("Sending")
                            }
                            Text(msg.sendState == "sending" ? "Sending…" : msg.sendState == "failed" ? "Not sent" : (msg.createdAt.map { Fmt.timeAgo($0) } ?? ""))
                                .font(NeemaFont.manrope(ChatType.text, msg.sendState == "failed" ? .semibold : .regular))
                                .foregroundColor(msg.sendState == "failed" ? (msg.sender == "ai" ? Palette.red300 : Palette.red800) : inbound ? (c.isDark ? c.muted : Palette.sage300) : fg.opacity(0.6))
                            // Reply to this message — a threaded quote (native on WhatsApp).
                            if inbound && !msg.body.trimmingCharacters(in: .whitespaces).isEmpty {
                                Button { cb.onReply(msg) } label: {
                                    Text("↩ Reply").font(NeemaFont.manrope(ChatType.text, .medium)).foregroundColor(c.isDark ? c.textMid : Palette.sage300)
                                }
                                .accessibilityLabel("Reply to this message")
                            }
                        }
                        .padding(.top, 4).padding(.horizontal, isMedia ? 4 : 0)
                        .frame(maxWidth: .infinity, alignment: inbound ? .leading : .trailing)
                    }
                    .padding(isMedia ? EdgeInsets(top: 6, leading: 6, bottom: 6, trailing: 6) : EdgeInsets(top: 10, leading: 16, bottom: 10, trailing: 16))
                    .background(shape.fill(bg))
                    .overlay(Group { if inbound || (c.isDark && msg.sender == "ai") { shape.stroke(c.isDark ? c.border : Palette.hairline2) } })
                    .frame(maxWidth: isMedia ? 360 : 520, alignment: inbound ? .leading : .trailing)
                    .fixedSize(horizontal: false, vertical: true)
                }
                .offset(x: drag)
                if inbound { Spacer(minLength: 0) }
            }
            // Swipe a bubble left→right (like WhatsApp) to reply to it.
            .gesture(
                DragGesture(minimumDistance: 20)
                    .onChanged { v in if inbound && v.translation.width > 0 && abs(v.translation.width) > abs(v.translation.height) { drag = min(v.translation.width, threshold * 1.5) } }
                    .onEnded { _ in if drag > threshold { cb.onReply(msg) }; withAnimation(.easeOut(duration: 0.15)) { drag = 0 } }
            )
            // Under a bubble that didn't go: why, and what to do about it. Nothing is lost.
            if msg.sendState == "failed" {
                FailedLine(msg: msg, color: c.isDark ? Palette.red400 : Palette.red700, cb: cb, end: true).padding(.top, 2)
            }
        }
        .frame(maxWidth: .infinity)
    }
}

/// WhatsApp's bubble: a tight corner on the side it came from.
private struct BubbleShape: Shape {
    let inbound: Bool
    func path(in rect: CGRect) -> Path {
        let r: CGFloat = 16, tight: CGFloat = 4
        let tl = inbound ? tight : r, tr = inbound ? r : tight
        var p = Path()
        p.move(to: CGPoint(x: rect.minX + tl, y: rect.minY))
        p.addLine(to: CGPoint(x: rect.maxX - tr, y: rect.minY))
        p.addArc(center: CGPoint(x: rect.maxX - tr, y: rect.minY + tr), radius: tr, startAngle: .degrees(-90), endAngle: .degrees(0), clockwise: false)
        p.addLine(to: CGPoint(x: rect.maxX, y: rect.maxY - r))
        p.addArc(center: CGPoint(x: rect.maxX - r, y: rect.maxY - r), radius: r, startAngle: .degrees(0), endAngle: .degrees(90), clockwise: false)
        p.addLine(to: CGPoint(x: rect.minX + r, y: rect.maxY))
        p.addArc(center: CGPoint(x: rect.minX + r, y: rect.maxY - r), radius: r, startAngle: .degrees(90), endAngle: .degrees(180), clockwise: false)
        p.addLine(to: CGPoint(x: rect.minX, y: rect.minY + tl))
        p.addArc(center: CGPoint(x: rect.minX + tl, y: rect.minY + tl), radius: tl, startAngle: .degrees(180), endAngle: .degrees(270), clockwise: false)
        p.closeSubpath()
        return p
    }
}

/// "Not delivered — … · Retry · Edit" under a send that didn't go.
private struct FailedLine: View {
    let msg: ThreadMsg
    let color: Color
    let cb: ThreadCallbacks
    var end: Bool = false
    @Environment(\.neema) private var c

    var body: some View {
        HStack(spacing: 8) {
            if end { Spacer(minLength: 0) }
            Text(msg.sendError ?? "Not sent").font(NeemaFont.manrope(ChatType.text)).lineSpacing(2).foregroundColor(color).multilineTextAlignment(end ? .trailing : .leading)
            Button { cb.onRetrySend(msg.id) } label: { Text("Retry").font(NeemaFont.manrope(ChatType.text, .semibold)).foregroundColor(Palette.moss600).padding(.horizontal, 6).padding(.vertical, 4) }
                .accessibilityLabel("Send it again")
            Button { cb.onEditFailed(msg.id) } label: { Text("Edit").font(NeemaFont.manrope(ChatType.text, .medium)).foregroundColor(c.muted).padding(.horizontal, 6).padding(.vertical, 4) }
                .accessibilityLabel("Edit the message")
            if !end { Spacer(minLength: 0) }
        }
        .frame(maxWidth: .infinity)
    }
}

/// WhatsApp-style quote: text left, the quoted photo's real thumbnail right.
private struct QuoteStrip: View {
    let q: QuotedRef
    let inbound: Bool
    let fg: Color
    @Environment(\.neema) private var c

    var body: some View {
        let img = q.mediaType == "image" ? q.mediaUrl : nil
        let preview = MessageKinds.templatePreview(q.text, direction: q.sender == "ai" || q.sender == "human_agent" ? "outbound" : "inbound")
        let raw = (preview ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let text: String = !raw.isEmpty && raw != "[image]" ? raw : img != nil ? "📷 Photo" : q.mediaType.map { "[\($0)]" } ?? "(media)"
        HStack(spacing: 0) {
            Rectangle().fill(inbound ? Palette.moss600 : Color.white.opacity(0.55)).frame(width: 2, height: 40)
            VStack(alignment: .leading, spacing: 1) {
                Text(q.sender == "user" ? "CUSTOMER" : q.sender == "ai" ? "NEEMA" : "YOU").font(NeemaFont.manrope(ChatType.text, .semibold)).tracking(0.5).foregroundColor(fg.opacity(0.7))
                Text(text).font(NeemaFont.manrope(ChatType.text)).lineLimit(2).foregroundColor(fg.opacity(0.8))
            }
            .padding(.horizontal, 6).padding(.vertical, 2)
            if let i = img, let u = URL(string: i) {
                AsyncImage(url: u) { im in im.resizable().scaledToFill() } placeholder: { Color.clear }
                    .frame(width: 40, height: 40).clipShape(RoundedRectangle(cornerRadius: 4)).padding(4)
            }
        }
        .background(RoundedRectangle(cornerRadius: 3).fill(inbound ? (c.isDark ? Palette.moss600.opacity(0.16) : Palette.sageQuote) : Color.white.opacity(0.14)))
        .padding(.bottom, 6)
    }
}

private struct BubbleBody: View {
    let msg: ThreadMsg
    let mediaUrl: String?
    let album: [ThreadMsg]?
    let channel: String?
    let inbound: Bool
    let fg: Color
    let brokenVideos: Set<String>
    let cb: ThreadCallbacks
    @Environment(\.neema) private var c

    var body: some View {
        let cctx = msg.commentContext
        let raw = msg.body
        let link: Color = inbound ? (c.isDark ? Palette.blue300 : Palette.blue600) : msg.sender == "ai" ? Palette.blue300 : Palette.emerald900
        let mt = msg.mediaType
        // Our public reply to a comment: threaded (↳ indented) under the comment.
        if cctx?.replyTo != nil {
            HStack(alignment: .top, spacing: 0) {
                Rectangle().fill(Palette.amber300.opacity(0.6)).frame(width: 2)
                Text("↳ ").foregroundColor(Palette.amber400).padding(.leading, 6)
                WaTextView(text: raw, color: fg, link: link)
            }
            .fixedSize(horizontal: false, vertical: true)
        } else if (cctx != nil && (cctx?.title != nil || cctx?.postId != nil)) || raw.hasPrefix("[comment]") {
            // An inbound comment: its post heads the run; the comment itself here.
            let body = raw.replacingOccurrences(of: "^\\[comment\\]\\s*", with: "", options: .regularExpression)
            if !body.isEmpty { WaTextView(text: body, color: fg, link: link) }
        } else if mt == nil || mediaUrl == nil {
            // A media message whose URL never landed: say what was sent, offer to fetch it back.
            if let kind = (mt == "video" ? "video" : mt == "image" ? "image" : nil), mediaUrl == nil {
                MediaFallback(kind: kind, messageId: msg.id, inbound: inbound, onRecover: cb.onRecover, onRecovered: { _ in })
            } else if let kind = MessageKinds.viewForRow(text: raw, mediaType: mt, meta: msg.meta, direction: msg.direction) {
                // A non-plain message drawn as what it IS (a location, a contact, a
                // reaction, a cart …); a type WhatsApp won't show us — or an old empty /
                // warning row — as a calm card that names it. Never a bare warning.
                MessageKindCard(view: kind, inbound: inbound, fg: fg)
            } else if let summary = MessageKinds.templateSummary(raw, direction: msg.direction) {
                TemplateBubble(summary: summary, badge: inbound ? nil : MessageKinds.outreachBadge(msg.meta, summary: true), ai: msg.sender == "ai", fg: fg)
            } else {
                // An unprompted outbound (a follow-up, a template, a reminder) says so
                // under its text, with Meta's delivery status when one was reported.
                VStack(alignment: .leading, spacing: 0) {
                    WaTextView(text: raw, color: fg, link: link)
                    if !inbound, let badge = MessageKinds.outreachBadge(msg.meta) { OutreachLine(badge: badge, ai: msg.sender == "ai") }
                }
            }
        } else if let mu = mediaUrl, let mt = mt {
            if mt == "image" || mt.hasPrefix("image/") {
                if let album = album {
                    let items = album.map { m in AlbumItem(src: m.mediaUrl ?? "", caption: { let t = m.body.trimmingCharacters(in: .whitespaces); return t.isEmpty || t.hasPrefix("[") ? nil : t }()) }
                    AlbumGrid(items: items) { i in cb.onView(.album(items: items, start: i)) }
                } else {
                    // media_caption = the AI's image analysis; text = the customer's own caption.
                    // Legacy rows leaked the analysis into text — never show it as a caption.
                    let analysis = msg.mediaCaption
                    let trimmed = raw.trimmingCharacters(in: .whitespaces)
                    let caption: String? = {
                        if raw.isEmpty || raw.hasPrefix("[") { return nil }
                        if let a = analysis?.trimmingCharacters(in: .whitespaces) {
                            if trimmed == a { return nil }
                            if trimmed.hasPrefix(String(a.prefix(40))) { return nil }
                        }
                        return raw
                    }()
                    ImageBubble(src: mu, analysis: analysis, caption: caption, inbound: inbound, messageId: msg.id, onView: cb.onView, onRecover: cb.onRecover)
                }
            } else if mt == "sticker" {
                RemoteImage(url: mu, contentMode: .fit) {}
                    .frame(width: 120, height: 120)
                    .onTapGesture { cb.onView(.image(url: mu)) }
            } else if mt == "video" || mt.hasPrefix("video/") {
                VideoBubble(src: mu, caption: raw.isEmpty || raw.hasPrefix("[") ? nil : raw, inbound: inbound, messageId: msg.id, brokenIds: brokenVideos, fg: fg, onView: cb.onView, onRecover: cb.onRecover)
            } else if mt == "audio" || mt.hasPrefix("audio/") {
                // inbound: the Whisper transcript lands in text; outbound: text = the AI's
                // spoken reply, media_caption = the cart summary.
                AudioBubble(src: mu, transcription: raw.isEmpty || raw.hasPrefix("[") ? nil : raw, cartText: inbound ? nil : msg.mediaCaption, inbound: inbound)
            } else {
                let fromUrl = mu.split(separator: "/").last.map { String($0).split(separator: "?").first.map(String.init) ?? "" } ?? ""
                let name = (!raw.trimmingCharacters(in: .whitespaces).isEmpty && !raw.hasPrefix("[")) ? raw : (msg.filename ?? (fromUrl.isEmpty ? "file" : fromUrl))
                DocumentTile(url: mu, name: name, inbound: inbound)
            }
        }
    }
}

struct WorkspaceWaitingCard: View {
    let hold: WorkspaceHold
    @Environment(\.neema) private var c

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Waiting · " + hold.reason).font(NeemaFont.manrope(ChatType.name, .bold))
            Text(hold.timeLabel).font(NeemaFont.manrope(ChatType.text, .semibold))
            Text("Automatic sales follow-ups are paused").font(NeemaFont.manrope(ChatType.text))
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 14).padding(.vertical, 9)
        .foregroundColor(SunriseInk.amber(c.isDark))
        .background(SunriseInk.peach(c.isDark))
    }
}
