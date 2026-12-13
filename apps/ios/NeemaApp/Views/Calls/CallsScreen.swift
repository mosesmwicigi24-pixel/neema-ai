import SwiftUI
import AVFoundation
import UserNotifications
import NeemaCore

/// Calls — history and details from the Neema Figma prototype
/// (components/views/CallsView.tsx, CALLING_UX.md §7; Android `CallsScreen`):
/// All calls · Follow-ups, each day's "Needs follow-up" first, then answered
/// calls, audio failures and the other calls folded away; a call back asks
/// first. A row opens its details: who, the outcome, Call back · Open chat,
/// the recording & notes, the timeline, and the customer. Phone: the details
/// replace the history; tablet (the desktop workspace, #462): side by side,
/// the newest follow-up open, and the latest answered callback above it.
struct CallsScreen: View {
    @EnvironmentObject private var app: AppModel

    var body: some View {
        if let model = app.callsScreen {
            CallsScreenBody(model: model)
        } else {
            LoadingView()
        }
    }
}

private struct CallsScreenBody: View {
    @ObservedObject var model: CallsScreenModel
    @EnvironmentObject private var app: AppModel
    @Environment(\.neema) private var c
    @Environment(\.scenePhase) private var scenePhase
    @SceneStorage("calls.ui") private var savedUi = ""
    @SceneStorage("calls.autoPicked") private var autoPicked = ""
    @State private var readiness = CallReadiness.ready

    private var vm: CallsViewModel { model.vm }

    var body: some View {
        let k = CallsColors.of(dark: c.isDark)
        GeometryReader { g in
            let width = g.size.width
            let wide = width >= 840
            let narrowTablet = width < 1080
            let shown = model.shown
            let callbacks = model.callbacks
            // Tablet: the latest answered callback stands above the open call.
            let latest = wide ? latestAnsweredCallback(model.list ?? [], callbacks) : nil
            // What opens first: the newest follow-up, else the newest call that isn't that callback.
            let first = shown.flatMap { firstToOpen($0, latest) }
            let all = (shown ?? []).map { $0.id }
            let ids = first.map { f in [f.id] + all.filter { $0 != f.id } } ?? all
            let pick = detailsPick(wide: wide, shownIds: ids, selected: model.selected?.id, autoPicked: autoPicked.isEmpty ? nil : autoPicked)
            let view: Call? = pick.select.flatMap { id in id == model.selected?.id ? model.selected : shown?.first { $0.id == id } }
            let recent = latest.flatMap { $0.callId != model.dismissedCallback && $0.callId != view?.callId ? $0 : nil }
            let changed: CallBack? = model.lastCallback.flatMap { last in
                callbacks[last.originalId].flatMap { $0.attempt.callId != last.previousAttempt ? $0 : nil }
            }
            let caughtUp = model.list != nil && model.followUps == 0 && model.loadError == nil

            HStack(alignment: .top, spacing: narrowTablet ? 16 : 24) {
                if wide || view == nil {
                    CallHistoryList(
                        model: model, shown: shown, selectedIds: Set([view?.callId, recent?.callId].compactMap { $0 }),
                        latestCallback: latest, wide: wide, readiness: readiness, changed: changed, caughtUp: caughtUp,
                        onReadiness: { Task { @MainActor in await readiness.fix(); refreshReadiness() } }
                    )
                    .frame(maxWidth: wide ? 520 : 600)
                    .frame(maxWidth: .infinity)
                }
                if view != nil || recent != nil {
                    ScrollView {
                        VStack(alignment: .leading, spacing: 0) {
                            if let r = recent { CallDetailView(model: model, c: r, recent: true, wide: wide) }
                            if let v = view {
                                CallDetailView(model: model, c: v, recent: false, wide: wide)
                                CallsCustomerSection(model: model, c: v, wide: wide)
                            }
                        }
                        .padding(.top, wide ? 24 : 8).padding(.bottom, 30)
                    }
                    .frame(width: wide ? (narrowTablet ? 360 : 402) : nil)
                    .frame(maxWidth: wide ? nil : 600)
                    .accessibilityLabel("Open call details")
                }
            }
            .frame(maxWidth: .infinity, alignment: .center)
            .padding(.horizontal, wide ? (narrowTablet ? 16 : 24) : (width < 360 ? 14 : 24))
            .frame(width: width, height: g.size.height)
            .onChange(of: pick) { _, p in
                if p.select != model.selected?.id { vm.select(p.select.flatMap { id in shown?.first { $0.id == id } }) }
                autoPicked = p.autoPicked ?? ""
            }
            .sheet(item: Binding(get: { model.confirm }, set: { if $0 == nil { model.cancelConfirm() } })) { call in
                CallbackDialog(c: call, wide: wide, callBusy: model.callBusy,
                               onCancel: { model.cancelConfirm() }, onConfirm: { vm.confirmCallBack(model.callbacks) })
                    .presentationDetents([.height(wide ? 300 : 340)])
                    .presentationBackground(k.bg)
            }
        }
        .background(k.bg)
        .onAppear {
            vm.restoreIfFresh(savedUi)
            vm.life.shown.update(true)
            refreshReadiness()
            consumeFocus()
        }
        .onDisappear { vm.life.shown.update(false) }
        .onChange(of: model.followUpsOnly) { savedUi = vm.saveUi() }
        .onChange(of: model.channelFilter) { savedUi = vm.saveUi() }
        .onChange(of: model.selected) { savedUi = vm.saveUi() }
        .onChange(of: app.callsFocusKey) { consumeFocus() }
        .onChange(of: model.list == nil) { consumeFocus() }
        // Re-check on return from the system settings page.
        .onChange(of: scenePhase) { _, p in if p == .active { refreshReadiness() } }
    }

    private func consumeFocus() {
        if let key = app.callsFocusKey, model.list != nil { vm.consumeFocus(key) }
    }

    private func refreshReadiness() {
        Task { @MainActor in readiness = await CallReadiness.of() }
    }
}

/// Back to the customer's chat — the row's thread when it has one, else the
/// number; a WhatsApp account ID with no thread yet asks the server for one.
/// `prefill` goes in the reply box, never sent.
@MainActor
private func openCallChat(_ app: AppModel, _ vm: CallsViewModel, _ c: Call, prefill: String? = nil) {
    let handle = callBackHandle(c)
    if handle.isEmpty && (c.conversationId ?? "").isEmpty { return }
    Task { @MainActor in
        let conv: String?
        do { conv = try await vm.chatFor(c) } catch {
            vm.host.toast("Couldn’t open the customer’s chat", .error)
            return
        }
        if let p = prefill, let id = conv { app.prefillComposer(convId: id, text: p); return }
        let byThread = channelOf(c.channel) == CallWords.MESSENGER || isWhatsAppAccountId(handle) || handle.isEmpty
        app.openConversationFor(byThread ? (conv ?? handle) : handle)
    }
}

// ── The history ───────────────────────────────────────────────────────────────

private struct CallHistoryList: View {
    @ObservedObject var model: CallsScreenModel
    let shown: [Call]?
    let selectedIds: Set<String>
    let latestCallback: Call?
    let wide: Bool
    let readiness: CallReadiness
    let changed: CallBack?
    let caughtUp: Bool
    let onReadiness: () -> Void
    @Environment(\.neema) private var c

    private var vm: CallsViewModel { model.vm }

    var body: some View {
        let k = CallsColors.of(dark: c.isDark)
        let groups = dayGroups(shown ?? [])
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 0) {
                header(k)
                if let r = model.restriction {
                    CallsMessage(text: "WhatsApp restricted calling on this number. \(restrictionText(r))", error: true,
                                 action: "Dismiss") { model.calls.dismissRestriction() }.padding(.bottom, 8)
                }
                if !readiness.ready { ReadinessCard(r: readiness, onFix: onReadiness).padding(.bottom, 8) }
                if let e = model.loadError {
                    CallsMessage(text: (shown ?? []).isEmpty ? "Couldn’t load calls. \(e)" : "Couldn’t refresh the list. \(e)", error: true,
                                 action: model.refreshing ? "Retrying…" : "Retry") { vm.refresh() }.padding(.bottom, 8)
                }
                HStack {
                    Text(model.followUpsOnly ? "Follow-ups" : "Call history").font(NeemaFont.manrope(16, .bold)).foregroundColor(k.ink)
                        .accessibilityAddTraits(.isHeader)
                    Spacer()
                    if let g = groups.first { Text(g.label).font(NeemaFont.manrope(11)).foregroundColor(k.sub) }
                }
                .padding(.bottom, 10)
                if let ch = changed, !(caughtUp && ch.answered) {
                    CallsResultBox(title: ch.answered ? "Callback answered" : "No answer on callback",
                                   text: "\(rowWho(ch.original)) \(ch.answered ? "no longer needs follow-up." : "stays in Needs follow-up.")",
                                   success: ch.answered).padding(.bottom, 8)
                }
                if caughtUp {
                    VStack(alignment: .leading, spacing: 6) {
                        if !model.followUpsOnly { CallsGroupLabel(text: "Needs follow-up") }
                        CallsCaughtUp(text: changed?.answered == true
                                      ? "The last callback was answered. No pending follow-ups in recent calls."
                                      : "No pending follow-ups in recent calls.")
                    }
                    .padding(.bottom, 13)
                }
                if shown == nil {
                    if model.loadError == nil {
                        ForEach(0..<4, id: \.self) { _ in
                            RoundedRectangle(cornerRadius: 15).fill(k.card).frame(height: 75).padding(.bottom, 8)
                        }
                        .accessibilityLabel("Loading calls")
                    }
                } else if shown!.isEmpty && !caughtUp {
                    Text(model.followUpsOnly ? "No follow-ups in this view." : "No calls in this view.")
                        .font(NeemaFont.manrope(13)).foregroundColor(k.sub).frame(maxWidth: .infinity).padding(.vertical, 32)
                } else {
                    ForEach(Array(groups.enumerated()), id: \.offset) { index, g in
                        dayGroup(g, index: index, k)
                    }
                }
            }
            .padding(.top, wide ? 24 : 14).padding(.bottom, 30)
        }
        .refreshable { await pullToRefresh() }
    }

    private func pullToRefresh() async {
        vm.refresh()
        for _ in 0..<200 {
            try? await Task.sleep(nanoseconds: 50_000_000)
            if !model.refreshing { break }
        }
    }

    private func header(_ k: CallsColors) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            Text("Calls").font(NeemaFont.manrope(wide ? 32 : 36, .extrabold)).tracking(wide ? -0.55 : -1.2).foregroundColor(k.ink)
                .accessibilityAddTraits(.isHeader)
            Text(model.anyMessenger ? "WhatsApp and Messenger voice calls" : "WhatsApp voice calls")
                .font(NeemaFont.manrope(14)).foregroundColor(k.sub)
            HStack(spacing: wide ? 4 : 3) {
                CallsTab(text: "All calls", selected: !model.followUpsOnly) { model.setFollowUpsOnly(false) }
                CallsTab(text: "Follow-ups", selected: model.followUpsOnly, count: shown == nil ? nil : model.followUps, clear: caughtUp) {
                    model.setFollowUpsOnly(true)
                }
            }
            .padding(wide ? 4 : 3)
            .background(RoundedRectangle(cornerRadius: wide ? 11 : 14).fill(k.tab))
            .padding(.top, wide ? 12 : 15)
            if model.anyMessenger {
                HStack(spacing: wide ? 8 : 5) {
                    ForEach([("all", "All apps"), (CallWords.WHATSAPP, "WhatsApp"), (CallWords.MESSENGER, "Messenger")], id: \.0) { pair in
                        CallsAppChip(id: pair.0, label: pair.1, selected: model.appFilter == pair.0, wide: wide) { model.setChannelFilter(pair.0) }
                    }
                }
                .padding(.top, wide ? 12 : 15)
            }
        }
        .padding(.bottom, wide ? 12 : 20)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder
    private func dayGroup(_ g: DayGroup, index: Int, _ k: CallsColors) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            if index > 0 { CallsGroupLabel(text: g.label).accessibilityAddTraits(.isHeader) }
            if !g.pending.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    CallsGroupLabel(text: "Needs follow-up")
                    ForEach(g.pending) { row($0, own: true) }
                }
            }
            if !g.answered.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    CallsGroupLabel(text: "Answered calls")
                    rowGroup(g.answered, k)
                }
            }
            if !g.audioFailed.isEmpty { rowGroup(g.audioFailed, k) }
            if !g.other.isEmpty {
                if g.otherFolded {
                    CallsOtherCalls(count: g.other.count, key: g.label) { rowGroup(g.other, k) }
                } else {
                    rowGroup(g.other, k)
                }
            }
        }
        .padding(.top, index > 0 ? 18 : 0)
    }

    private func rowGroup(_ rows: [Call], _ k: CallsColors) -> some View {
        let shape = RoundedRectangle(cornerRadius: wide ? 13 : 15)
        return VStack(spacing: 0) {
            ForEach(Array(rows.enumerated()), id: \.offset) { i, c in
                if i > 0 { Rectangle().fill(k.hairline).frame(height: 1).padding(.leading, 62).padding(.trailing, 10) }
                row(c, own: false)
            }
        }
        .background(shape.fill(k.card))
        .clipShape(shape)
        .overlay(shape.stroke(k.line, lineWidth: 1))
    }

    private func row(_ call: Call, own: Bool) -> some View {
        CallsRow(
            c: call, callback: model.callbacks[call.callId], own: own, wide: wide, selected: selectedIds.contains(call.callId),
            canCallBack: vm.canCallBack(call), callBusy: model.callBusy,
            onOpen: {
                if wide && call.callId == latestCallback?.callId { model.dismissCallback(nil) } else { vm.select(call) }
            },
            onCallBack: { vm.askCallBack(call) }
        )
    }
}

private struct CallsGroupLabel: View {
    let text: String
    @Environment(\.neema) private var c
    var body: some View {
        Text(text).font(NeemaFont.manrope(11, .bold)).foregroundColor(CallsColors.of(dark: c.isDark).sub)
    }
}

/// "Other calls (n)": folded away under the featured ones.
private struct CallsOtherCalls<Content: View>: View {
    let count: Int
    let key: String
    @ViewBuilder let content: () -> Content
    @State private var open = false
    @Environment(\.neema) private var c
    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Button { open.toggle() } label: {
                HStack(spacing: 4) {
                    CallGlyphIcon(glyph: .chevron).rotationEffect(.degrees(open ? 90 : 0))
                    Text("Other calls (\(count))").font(NeemaFont.manrope(11)).foregroundColor(CallsColors.of(dark: c.isDark).sub)
                }
                .frame(minHeight: 36).contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(open ? "Hide other calls" : "Show other calls (\(count))")
            if open { content() }
        }
    }
}

private struct CallsTab: View {
    let text: String
    let selected: Bool
    var count: Int? = nil
    var clear = false
    let action: () -> Void
    @Environment(\.neema) private var c
    var body: some View {
        let k = CallsColors.of(dark: c.isDark)
        Button(action: action) {
            HStack(spacing: 8) {
                Text(text).font(NeemaFont.manrope(11, .bold)).foregroundColor(selected ? k.ink : k.sub).lineLimit(1)
                if let n = count {
                    Text("\(n)").font(NeemaFont.manrope(10)).monospacedDigit().foregroundColor(clear ? k.positive : k.accent)
                        .padding(.horizontal, 5).padding(.vertical, 1).frame(minWidth: 23)
                        .background(Capsule().fill(clear ? k.positiveFill : k.accentFill))
                }
            }
            .frame(maxWidth: .infinity, minHeight: 36)
            .padding(.horizontal, 5)
            .background(RoundedRectangle(cornerRadius: 11).fill(selected ? (c.isDark ? k.active : k.bg) : Color.clear))
            .overlay(RoundedRectangle(cornerRadius: 11).stroke(selected && !c.isDark ? k.line : Color.clear, lineWidth: 1))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Show \(text)\(count.map { ", \($0)" } ?? "")")
        .accessibilityAddTraits(selected ? [.isSelected] : [])
    }
}

/// One app filter: "All apps" / WhatsApp / Messenger, with the app's badge.
private struct CallsAppChip: View {
    let id: String
    let label: String
    let selected: Bool
    let wide: Bool
    let action: () -> Void
    @Environment(\.neema) private var c
    var body: some View {
        let k = CallsColors.of(dark: c.isDark)
        Button(action: action) {
            Group {
                if id == "all" { Text(label).font(NeemaFont.manrope(11, .bold)).foregroundColor(selected ? k.ink : k.sub) }
                else { CallsChannelBadge(channel: id, color: selected ? k.ink : k.sub, bold: true) }
            }
            .padding(.horizontal, 9).frame(minHeight: wide ? 31 : 36)
            .background(Capsule().fill(selected ? k.active : Color.clear))
            .frame(minHeight: 44).contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Show \(label) calls")
        .accessibilityAddTraits(selected ? [.isSelected] : [])
    }
}

/// The app a call was on, its glyph and name (CallsView.tsx ChannelBadge).
private struct CallsChannelBadge: View {
    let channel: String?
    var color: Color? = nil
    var size: CGFloat = 11
    var bold = false
    @Environment(\.neema) private var c
    var body: some View {
        HStack(spacing: 5) {
            ChannelGlyph(channel: channel, size: 14, waTint: CallInk.whatsApp)
            Text(channelLabel(channel)).font(NeemaFont.manrope(size, bold ? .bold : .regular))
                .foregroundColor(color ?? CallsColors.of(dark: c.isDark).sub).lineLimit(1)
        }
    }
}

/// The history's message line (`.message`): a note, or an error with one action.
private struct CallsMessage: View {
    let text: String
    let error: Bool
    var action: String? = nil
    var onAction: () -> Void = {}
    @Environment(\.neema) private var c
    var body: some View {
        let k = CallsColors.of(dark: c.isDark)
        let ink = error ? k.danger : k.accent
        HStack(spacing: 8) {
            Text(text).font(NeemaFont.manrope(11)).foregroundColor(ink).frame(maxWidth: .infinity, alignment: .leading).padding(.vertical, 5)
            if let a = action {
                Button(action: onAction) {
                    Text(a).font(NeemaFont.manrope(11, .bold)).underline().foregroundColor(ink).padding(.horizontal, 6).frame(minHeight: 44)
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.leading, 12).padding(.trailing, 6).padding(.vertical, 4)
        .background(RoundedRectangle(cornerRadius: 12).fill(error ? k.dangerFill : k.accentFill))
        .accessibilityElement(children: .combine)
    }
}

/// "Callback answered" / "No answer on callback" (`.result`).
private struct CallsResultBox: View {
    let title: String
    let text: String
    let success: Bool
    @Environment(\.neema) private var c
    var body: some View {
        let k = CallsColors.of(dark: c.isDark)
        VStack(alignment: .leading, spacing: 2) {
            Text(title).font(NeemaFont.manrope(11, .extrabold)).foregroundColor(success ? k.positive : k.accent)
            Text(text).font(NeemaFont.manrope(11)).foregroundColor(k.sub)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 12).padding(.vertical, 9)
        .background(RoundedRectangle(cornerRadius: 12).fill(success ? k.positiveFill : k.accentFill))
        .accessibilityElement(children: .combine)
    }
}

/// "All caught up": no follow-up is owed.
private struct CallsCaughtUp: View {
    let text: String
    @Environment(\.neema) private var c
    var body: some View {
        let k = CallsColors.of(dark: c.isDark)
        HStack(spacing: 12) {
            ZStack {
                Circle().fill(k.bg)
                WebIcon(glyph: CallIcons.check, size: 18).foregroundColor(k.positive)
            }
            .frame(width: 37, height: 37)
            VStack(alignment: .leading, spacing: 0) {
                Text("All caught up").font(NeemaFont.manrope(15, .extrabold)).foregroundColor(k.positive)
                Text(text).font(NeemaFont.manrope(11)).foregroundColor(k.sub)
            }
            Spacer(minLength: 0)
        }
        .padding(13)
        .background(RoundedRectangle(cornerRadius: 12).fill(k.positiveFill))
        .accessibilityElement(children: .combine)
    }
}

private struct CallsRow: View {
    let c: Call
    let callback: CallBack?
    let own: Bool
    let wide: Bool
    let selected: Bool
    let canCallBack: Bool
    let callBusy: Bool
    let onOpen: () -> Void
    let onCallBack: () -> Void
    @Environment(\.neema) private var theme

    var body: some View {
        let k = CallsColors.of(dark: theme.isDark)
        let v = callRowView(c, callback)
        let who = rowWho(c)
        let app = channelLabel(c.channel)
        let time = Fmt.time(c.startedAt)
        let toneInk: Color = v.tone == .missed ? k.danger : (v.tone == .answered ? k.positive : k.sub)
        let shape = RoundedRectangle(cornerRadius: wide ? 13 : 15)
        HStack(spacing: 8) {
            Button(action: onOpen) {
                HStack(spacing: wide ? 6 : 10) {
                    ZStack {
                        RoundedRectangle(cornerRadius: 13).fill(v.tone == .missed ? k.dangerIcon : (v.tone == .answered ? k.positiveFill : k.active))
                        switch v.glyph {
                        case .missed: CallGlyphIcon(glyph: .missed)
                        case .incoming: CallGlyphIcon(glyph: .incoming)
                        case .phone: CallGlyphIcon(glyph: .phone)
                        // The phone shows the plain handset; the tablet the Figma's answered-callback one.
                        case .returned: CallGlyphIcon(glyph: wide ? .returned : .phone)
                        }
                    }
                    .frame(width: 42, height: 42)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(who).font(NeemaFont.manrope(16, .bold)).tracking(-0.18).foregroundColor(k.ink).lineLimit(1)
                        resultLine(v, toneInk: toneInk, k).font(NeemaFont.manrope(11)).lineLimit(2)
                        FlowLayout(spacing: 4, lineSpacing: 2) {
                            CallsChannelBadge(channel: c.channel)
                            if let o = v.original { Text("· Originally missed at \(Fmt.time(o.startedAt))").font(NeemaFont.manrope(11)).foregroundColor(k.sub) }
                            if c.hasVoicemail { Text(CallWords.VOICEMAIL).font(NeemaFont.manrope(11)).foregroundColor(k.sub) }
                            if !(c.summary ?? "").isEmpty { Text("· Summary").font(NeemaFont.manrope(11)).foregroundColor(k.sub) }
                            else if c.hasRecording { Text("· Recorded").font(NeemaFont.manrope(11)).foregroundColor(k.sub) }
                        }
                    }
                    Spacer(minLength: 0)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("\(who), \(v.label), details, \(app)")
            .accessibilityAddTraits(selected ? [.isSelected] : [])
            VStack(spacing: 2) {
                if !time.isEmpty {
                    Text(v.retry != nil ? "Missed at \(time)" : time).font(NeemaFont.manrope(10.5)).monospacedDigit().foregroundColor(k.sub).lineLimit(1)
                }
                if canCallBack { callButton(v, who: who, app: app, k) }
            }
        }
        .padding(.horizontal, wide ? 7 : 10).padding(.vertical, 8)
        .frame(minHeight: wide ? 72 : 81)
        .background(selected ? k.active : (own ? k.dangerFill : Color.clear))
        .clipShape(RoundedRectangle(cornerRadius: own ? (wide ? 13 : 15) : 0))
        .overlay(shape.stroke(own ? k.dangerLine : Color.clear, lineWidth: 1))
    }

    private func resultLine(_ v: CallRowView, toneInk: Color, _ k: CallsColors) -> Text {
        var t = Text(v.label + (v.retry.map { " · \(Fmt.time($0.attempt.startedAt))" } ?? "")).bold().foregroundColor(toneInk)
        let d = fmtCallDuration(c.duration)
        if !d.isEmpty { t = t + Text(" · \(d)").foregroundColor(k.sub) }
        if let a = agentFirst(c.agentName) { t = t + Text(" · \(a)").foregroundColor(k.sub) }
        return t
    }

    @ViewBuilder
    private func callButton(_ v: CallRowView, who: String, app: String, _ k: CallsColors) -> some View {
        let label = "\(v.retry != nil ? "Retry call to" : "Call back") \(who) on \(app)"
        Button(action: onCallBack) {
            if c.followUpOpen {
                HStack(spacing: 5) {
                    CallGlyphIcon(glyph: .callback)
                    Text(v.retry != nil ? "Retry call" : "Call back").font(NeemaFont.manrope(11, .bold)).foregroundColor(k.accent).lineLimit(1)
                }
                .padding(.horizontal, 8).frame(minHeight: wide ? 32 : 44)
                .background(RoundedRectangle(cornerRadius: wide ? 11 : 12).fill(k.accentFill))
                .frame(minHeight: 44).contentShape(Rectangle())
            } else {
                ZStack {
                    if wide { RoundedRectangle(cornerRadius: 10).fill(k.tab).frame(width: 34, height: 30) }
                    else { Circle().fill(k.tab).frame(width: 44, height: 44) }
                    CallGlyphIcon(glyph: .phone)
                }
                .frame(minWidth: 44, minHeight: 44).contentShape(Rectangle())
            }
        }
        .buttonStyle(.plain)
        .disabled(callBusy)
        .opacity(callBusy ? 0.5 : 1)
        .accessibilityLabel(label)
    }
}

// ── The details ───────────────────────────────────────────────────────────────

/// One call's details (CallsView.tsx CallDetail): back / close, the follow-up
/// tag, who, the app and outcome, Call back · Open chat, Mark follow-up done,
/// the recording & notes and the timeline. `recent`: the tablet's latest
/// answered callback, shown above the open call.
private struct CallDetailView: View {
    @ObservedObject var model: CallsScreenModel
    let c: Call
    let recent: Bool
    let wide: Bool
    @EnvironmentObject private var app: AppModel
    @Environment(\.neema) private var theme

    private var vm: CallsViewModel { model.vm }

    var body: some View {
        let k = CallsColors.of(dark: theme.isDark)
        let who = rowWho(c)
        let appName = channelLabel(c.channel)
        let canCall = vm.canCallBack(c)
        let canChat = !callBackHandle(c).isEmpty || !(c.conversationId ?? "").isEmpty
        let notes = hasCallNotes(c)
        let badge = statusBadge(c)
        VStack(alignment: .leading, spacing: recent ? 10 : 12) {
            HStack {
                Button { if recent { model.dismissCallback(c.callId) } else { vm.select(nil) } } label: {
                    HStack(spacing: 6) {
                        CallGlyphIcon(glyph: .back)
                        Text(wide ? "Close" : "All calls").font(NeemaFont.manrope(11, .bold)).foregroundColor(k.sub)
                    }
                    .frame(minHeight: 44).contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(!wide ? "Back to all calls" : (recent ? "Close recent callback" : "Close call details"))
                Spacer()
                if c.followUpOpen {
                    Text("Follow-up open").font(NeemaFont.manrope(11)).foregroundColor(k.danger)
                        .padding(.horizontal, 8).padding(.vertical, 3).background(Capsule().fill(k.dangerFill))
                }
            }
            HStack(spacing: 13) {
                let initials = initialsOf(who)
                ZStack {
                    Circle().fill(k.active)
                    // A bare number has no initials: a handset, as the call card shows.
                    if initials.isEmpty || initials.first!.isNumber { CallGlyphIcon(glyph: .phone, tint: k.ink) }
                    else { Text(initials).font(NeemaFont.fixed(16, .bold)).foregroundColor(k.ink) }
                }
                .frame(width: wide ? 52 : 58, height: wide ? 52 : 58)
                VStack(alignment: .leading, spacing: 0) {
                    Text(who).font(NeemaFont.manrope(recent ? 24 : 28, .extrabold)).tracking(-0.7).foregroundColor(k.ink)
                        .fixedSize(horizontal: false, vertical: true).accessibilityAddTraits(.isHeader)
                    if !(c.name ?? "").trimmingCharacters(in: .whitespaces).isEmpty, let wa = c.waId, !wa.isEmpty {
                        Text(Fmt.formatPhone(wa)).font(NeemaFont.manrope(12)).foregroundColor(k.sub)
                    } else if wide {
                        Text("\(appName) contact").font(NeemaFont.manrope(12)).foregroundColor(k.sub)
                    }
                }
            }
            FlowLayout(spacing: 6, lineSpacing: 4) {
                CallsChannelBadge(channel: c.channel, size: 12)
                HStack(spacing: 4) {
                    // The tablet's workspace drops the arrow (CallsView.module.css).
                    if !wide { WebIcon(glyph: CallIcons.of(callRowWords(c).icon), size: 13).foregroundColor(badge.positive ? k.positive : k.sub) }
                    Text(badge.word).font(NeemaFont.manrope(12, .bold)).foregroundColor(badge.positive ? k.positive : k.sub)
                }
                .padding(.horizontal, 7).padding(.vertical, 2)
                .background(Capsule().fill(badge.positive ? k.positiveFill : k.active))
                let d = fmtCallDuration(c.duration)
                if !d.isEmpty { Text("· \(d)").font(NeemaFont.manrope(12)).foregroundColor(k.sub) }
                if c.hasVoicemail { Text(CallWords.VOICEMAIL).font(NeemaFont.manrope(12)).foregroundColor(k.sub) }
            }
            HStack(spacing: 8) {
                if canCall {
                    CallsDetailButton(text: model.callBusy ? "On a call" : "Call back", glyph: .detailPhone, primary: true, wide: wide,
                                      enabled: !model.callBusy) { vm.askCallBack(c) }
                }
                if canChat {
                    CallsDetailButton(text: c.hasVoicemail ? "Open chat to listen" : "Open chat", glyph: .chat, primary: false, wide: wide) {
                        openCallChat(app, vm, c)
                    }
                }
            }
            if c.followUpOpen {
                let busy = model.doneBusy.contains(c.callId)
                Button { vm.markFollowUpDone(c) } label: {
                    Text(busy ? "Saving…" : "Mark follow-up done").font(NeemaFont.manrope(12)).underline().foregroundColor(k.accent)
                        .padding(.horizontal, 8).frame(minHeight: 44).contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .disabled(busy)
            }
            VStack(alignment: .leading, spacing: 7) {
                Text("Recording & notes").font(NeemaFont.manrope(16, .bold)).foregroundColor(k.ink).accessibilityAddTraits(.isHeader)
                if notes && !recent, let t = model.transcript, t.callId == c.callId {
                    CallNotesView(t: t, c: c, model: model, canChat: canChat)
                } else if notes && !recent {
                    Text("Loading recording…").font(NeemaFont.manrope(13)).foregroundColor(k.sub)
                } else if notes, let s = c.summary, !s.trimmingCharacters(in: .whitespaces).isEmpty {
                    Text(s).font(NeemaFont.manrope(13)).foregroundColor(k.sub)
                } else {
                    Text(noRecordingLine(c)).font(NeemaFont.manrope(13)).foregroundColor(k.sub)
                }
            }
            .padding(.top, recent ? 0 : 8)
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text("Timeline").font(NeemaFont.manrope(16, .bold)).foregroundColor(k.ink).accessibilityAddTraits(.isHeader)
                    Spacer()
                    Text(Fmt.dayLabel(c.startedAt)).font(NeemaFont.manrope(11)).foregroundColor(k.sub)
                }
                CallsTimeline(c: c)
            }
            .padding(.top, recent ? 0 : 8)
            if recent { Rectangle().fill(k.line).frame(height: 1) }
        }
        .padding(.bottom, recent ? 18 : 0)
        .accessibilityElement(children: .contain)
        .accessibilityLabel(recent ? "Recent callback, \(who)" : "Call details, \(who)")
        .onAppear { if notes && !recent { vm.openTranscript(c.callId) } }
        .onChange(of: c.callId) { _, id in if hasCallNotes(c) && !recent { vm.openTranscript(id) } }
    }
}

private struct CallsDetailButton: View {
    let text: String
    let glyph: CallGlyph
    let primary: Bool
    let wide: Bool
    var enabled = true
    let action: () -> Void
    @Environment(\.neema) private var c
    var body: some View {
        let k = CallsColors.of(dark: c.isDark)
        Button(action: action) {
            HStack(spacing: 6) {
                CallGlyphIcon(glyph: glyph, tint: primary ? k.buttonInk : nil)
                Text(text).font(NeemaFont.manrope(11, .bold)).foregroundColor(primary ? k.buttonInk : k.ink).lineLimit(1)
            }
            .frame(maxWidth: .infinity, minHeight: wide ? 40 : 44)
            .padding(.horizontal, 7)
            .background(RoundedRectangle(cornerRadius: 13).fill(primary ? k.button : k.card))
            .frame(minHeight: 44).contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(!enabled)
        .opacity(enabled ? 1 : 0.5)
    }
}

/// Rang → answered by → ended, with the waits and the talk time.
private struct CallsTimeline: View {
    let c: Call
    @Environment(\.neema) private var theme
    var body: some View {
        let k = CallsColors.of(dark: theme.isDark)
        VStack(alignment: .leading, spacing: 5) {
            ForEach(Array(timelineSteps(c).enumerated()), id: \.offset) { _, s in
                HStack(alignment: .top, spacing: 12) {
                    Circle().fill(s.tone == .information ? k.information : (s.tone == .positive ? k.positive : k.danger))
                        .frame(width: 6, height: 6).padding(.top, 7)
                    Text(s.label).font(NeemaFont.manrope(13)).foregroundColor(k.sub).frame(maxWidth: .infinity, alignment: .leading)
                    if let at = s.at { Text(Fmt.time(at)).font(NeemaFont.manrope(10)).monospacedDigit().foregroundColor(k.sub).padding(.top, 2) }
                }
            }
        }
    }
}

/// The recording & notes (CallsView.tsx CallTranscript): Play recording, the
/// full transcript by speaker, the summary, next step and facts, the
/// suggested follow-up with "Use as reply", and transcription on demand.
private struct CallNotesView: View {
    let t: TranscriptUi
    let c: Call
    @ObservedObject var model: CallsScreenModel
    let canChat: Bool
    @EnvironmentObject private var app: AppModel
    @Environment(\.neema) private var theme
    @State private var playing = false

    private var vm: CallsViewModel { model.vm }

    var body: some View {
        let k = CallsColors.of(dark: theme.isDark)
        VStack(alignment: .leading, spacing: 8) {
            if let data = t.data {
                let state = transcriptState(data)
                let url = data.hasRecording ? data.recordingUrl.flatMap { $0.isEmpty ? nil : recordingUrl($0) } : nil
                if let u = url {
                    if playing { CallsRecordingPlayer(url: u) }
                    else {
                        Button { playing = true } label: {
                            HStack(spacing: 10) {
                                ZStack { Circle().fill(k.active); CallGlyphIcon(glyph: .play) }.frame(width: 36, height: 36)
                                VStack(alignment: .leading, spacing: 0) {
                                    Text("Play recording").font(NeemaFont.manrope(11, .bold)).foregroundColor(k.ink)
                                    let d = fmtCallDuration(c.duration)
                                    if !d.isEmpty { Text(d).font(NeemaFont.manrope(11)).foregroundColor(k.sub) }
                                }
                                Spacer(minLength: 0)
                                CallGlyphIcon(glyph: .wave)
                            }
                            .padding(.horizontal, 12).padding(.vertical, 9)
                            .background(RoundedRectangle(cornerRadius: 15).fill(k.card))
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    }
                }
                if let text = data.transcript, !text.isEmpty {
                    VStack(alignment: .leading, spacing: 6) {
                        Button { vm.toggleFull() } label: {
                            HStack {
                                Text("\(t.showFull ? "Hide" : "Show") full transcript\(data.language.flatMap { $0.isEmpty ? nil : " · \($0)" } ?? "")")
                                    .font(NeemaFont.manrope(11, .bold)).foregroundColor(k.ink)
                                Spacer()
                                CallGlyphIcon(glyph: .chevron).rotationEffect(.degrees(t.showFull ? 90 : 0))
                            }
                            .frame(minHeight: 44).contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        if t.showFull {
                            if let turns = transcriptTurns(text) {
                                ForEach(Array(turns.enumerated()), id: \.offset) { _, turn in
                                    VStack(alignment: .leading, spacing: 0) {
                                        Text(turn.speaker).font(NeemaFont.manrope(11, .bold)).foregroundColor(k.ink)
                                        Text(turn.text).font(NeemaFont.manrope(13)).foregroundColor(k.sub)
                                    }
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .padding(.horizontal, 10).padding(.vertical, 6)
                                    .background(RoundedRectangle(cornerRadius: 10).fill(k.card))
                                }
                            } else {
                                Text(text).font(NeemaFont.manrope(13)).foregroundColor(k.sub)
                            }
                        }
                        Rectangle().fill(k.hairline).frame(height: 1)
                    }
                }
                let insights = data.insights ?? c.insights
                let summary = [data.summary, c.summary].compactMap { $0 }.first { !$0.trimmingCharacters(in: .whitespaces).isEmpty }
                let prices = callPrices(data.insightsRaw).isEmpty ? callPrices(c.insightsRaw) : callPrices(data.insightsRaw)
                if let s = summary { block("Call summary", [s], accent: false, bullets: false, k) }
                if let n = insights?.nextAction { block("Next step", [n], accent: true, bullets: false, k) }
                ForEach([("Products", insights?.products ?? []), ("Prices mentioned", prices), ("Objections", insights?.objections ?? []),
                         ("Commitments", insights?.commitments ?? [])].filter { !$0.1.isEmpty }, id: \.0) { pair in
                    block(pair.0, pair.1, accent: false, bullets: true, k)
                }
                if let f = insights?.followUpMessage?.trimmingCharacters(in: .whitespacesAndNewlines), !f.isEmpty {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Suggested follow-up").font(NeemaFont.manrope(11, .bold)).foregroundColor(k.ink)
                        Text(f).font(NeemaFont.manrope(13)).foregroundColor(k.sub)
                        if canChat {
                            Button { openCallChat(app, vm, c, prefill: f) } label: {
                                HStack(spacing: 6) {
                                    CallGlyphIcon(glyph: .reply)
                                    Text("Use as reply").font(NeemaFont.manrope(11, .bold)).foregroundColor(k.accent)
                                }
                                .frame(minHeight: 44).contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            Text("Opens the chat with it in the reply box. Nothing is sent.").font(NeemaFont.manrope(11)).foregroundColor(k.sub)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 12).padding(.vertical, 10)
                    .background(RoundedRectangle(cornerRadius: 15).fill(k.card))
                }
                if state == "queued" || state == "processing" {
                    Text("Transcribing recording…").font(NeemaFont.manrope(13)).foregroundColor(k.sub)
                }
                if state == "recorded" || state == "failed" {
                    CallsMessage(
                        text: state == "failed" ? "Transcription failed\(transcriptFailureText(data).map { " · \($0)" } ?? "")." : "Recording saved.",
                        error: state == "failed",
                        action: t.busy ? "Starting…" : (state == "failed" ? "Retry" : "Transcribe & summarise")
                    ) { if !t.busy { vm.runTranscribe() } }
                }
                if (state == "none" || state.isEmpty) && !data.hasRecording {
                    Text("No recording was captured for this call.").font(NeemaFont.manrope(13)).foregroundColor(k.sub)
                }
                if data.hasRecording && url == nil {
                    Text("The recording couldn’t be loaded.").font(NeemaFont.manrope(13)).foregroundColor(k.sub)
                }
                if let e = t.err { CallsMessage(text: e, error: true) }
            } else if let e = t.loadErr {
                CallsMessage(text: "Couldn’t load recording details. \(e)", error: true, action: "Retry") { vm.retryTranscript() }
            } else {
                Text("Loading recording…").font(NeemaFont.manrope(13)).foregroundColor(k.sub)
            }
        }
    }

    private func block(_ title: String, _ lines: [String], accent: Bool, bullets: Bool, _ k: CallsColors) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title).font(NeemaFont.manrope(11, .bold)).foregroundColor(accent ? k.accent : k.ink)
            ForEach(Array(lines.enumerated()), id: \.offset) { _, l in
                Text(bullets ? "•  \(l)" : l).font(NeemaFont.manrope(13)).foregroundColor(k.sub)
            }
        }
    }
}

/// The customer under the call (CallsView.tsx CustomerPanel): "Customer · name",
/// opening to their full panel (profile, lead score, orders). The tablet
/// shows who they are under it while it is closed.
private struct CallsCustomerSection: View {
    @ObservedObject var model: CallsScreenModel
    let c: Call
    let wide: Bool
    @EnvironmentObject private var app: AppModel
    @Environment(\.neema) private var theme
    @State private var open = false

    var body: some View {
        let k = CallsColors.of(dark: theme.isDark)
        let messenger = channelOf(c.channel) == CallWords.MESSENGER
        let handle = callHandle(c)
        let who = rowWho(c)
        if !handle.isEmpty {
            VStack(alignment: .leading, spacing: 0) {
                Rectangle().fill(k.line).frame(height: 1)
                Button { open.toggle() } label: {
                    HStack(spacing: 10) {
                        if wide {
                            Text("CUSTOMER").font(NeemaFont.manrope(11)).foregroundColor(k.sub)
                        } else {
                            VStack(alignment: .leading, spacing: 0) {
                                Text("Customer").font(NeemaFont.manrope(13, .bold)).foregroundColor(k.ink)
                                Text(who).font(NeemaFont.manrope(11)).foregroundColor(k.sub)
                            }
                        }
                        Spacer()
                        CallGlyphIcon(glyph: .chevron).rotationEffect(.degrees(open ? 90 : 0))
                    }
                    .padding(.vertical, wide ? 8 : 14).frame(minHeight: 44).contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(open ? "Hide customer" : "Show customer, \(who)")
                if open {
                    // A synthetic conversation handle is enough — the panel fetches the real CRM profile by wa_id itself.
                    let conv = Conversation(id: "call:\(c.callId)", waId: messenger ? nil : handle, externalId: handle, lastMessageAt: c.startedAt,
                                            name: c.name, channel: messenger ? CallWords.MESSENGER : CallWords.WHATSAPP)
                    CustomerPanelView(conversation: conv, onClose: { open = false },
                                      onOpenIdentity: { _, externalId in app.openConversationFor(externalId) },
                                      onNameChange: { _, _ in model.vm.load() })
                        .frame(height: 560)
                        .background(theme.bg2)
                        .clipShape(RoundedRectangle(cornerRadius: 13))
                } else if wide {
                    VStack(alignment: .leading, spacing: 12) {
                        HStack(spacing: 10) {
                            ZStack {
                                Circle().fill(avatarColor(who))
                                Text(initialsOf(who).isEmpty ? "?" : initialsOf(who)).font(NeemaFont.fixed(13, .medium)).foregroundColor(.white)
                            }
                            .frame(width: 40, height: 40)
                            VStack(alignment: .leading, spacing: 0) {
                                Text(who).font(NeemaFont.manrope(12, .bold)).foregroundColor(k.ink)
                                Text("\(channelLabel(c.channel)) profile").font(NeemaFont.manrope(11)).foregroundColor(k.sub)
                                if !messenger, let wa = c.waId, !wa.isEmpty { Text(Fmt.formatPhone(wa)).font(NeemaFont.manrope(11)).foregroundColor(k.sub) }
                            }
                        }
                        CallsChannelBadge(channel: c.channel, size: 12)
                    }
                }
            }
            .padding(.top, 20)
        }
    }
}

/// "Call {who}?" — a call back asks first (CallsView.tsx callbackDialog).
private struct CallbackDialog: View {
    let c: Call
    let wide: Bool
    let callBusy: Bool
    let onCancel: () -> Void
    let onConfirm: () -> Void
    @Environment(\.neema) private var theme

    var body: some View {
        let k = CallsColors.of(dark: theme.isDark)
        let appName = channelLabel(c.channel)
        VStack(spacing: wide ? 12 : 7) {
            if !wide {
                ZStack { RoundedRectangle(cornerRadius: 16).fill(k.accentFill); CallGlyphIcon(glyph: .callback) }
                    .frame(width: 46, height: 46).padding(.bottom, 5)
            }
            Text((wide ? "Callback" : appName).uppercased()).font(NeemaFont.manrope(11, .extrabold)).foregroundColor(k.accent)
            Text("Call \(rowWho(c))?").font(NeemaFont.manrope(20, .extrabold)).foregroundColor(k.ink).multilineTextAlignment(.center)
                .accessibilityAddTraits(.isHeader)
            Text("Start a voice call on \(appName).").font(NeemaFont.manrope(13)).foregroundColor(k.sub).multilineTextAlignment(.center)
            if wide {
                VStack(spacing: 0) { callButton(k); cancelButton(k) }
            } else {
                HStack(spacing: 8) { cancelButton(k); callButton(k) }.padding(.top, 15)
            }
        }
        .padding(.horizontal, 24).padding(.top, 23).padding(.bottom, 25)
        .frame(maxWidth: wide ? 368 : 352)
    }

    private func cancelButton(_ k: CallsColors) -> some View {
        Button(action: onCancel) {
            Text("Cancel").font(NeemaFont.manrope(14, .bold)).foregroundColor(wide ? k.sub : k.ink)
                .frame(maxWidth: .infinity, minHeight: 44)
                .background(RoundedRectangle(cornerRadius: 13).fill(wide ? Color.clear : k.card))
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func callButton(_ k: CallsColors) -> some View {
        Button(action: onConfirm) {
            Text("Call back").font(NeemaFont.manrope(14, .bold)).foregroundColor(k.buttonInk)
                .frame(maxWidth: .infinity, minHeight: 44)
                .background(RoundedRectangle(cornerRadius: 13).fill(k.button))
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(callBusy)
        .opacity(callBusy ? 0.5 : 1)
    }
}

/// Why a call might not ring this phone, drawn as the Figma's "Call notifications" card.
private struct ReadinessCard: View {
    let r: CallReadiness
    let onFix: () -> Void
    @Environment(\.neema) private var c
    var body: some View {
        let k = CallsColors.of(dark: c.isDark)
        HStack(alignment: .top, spacing: 12) {
            CallGlyphIcon(glyph: .notification).padding(.top, 5)
            VStack(alignment: .leading, spacing: 0) {
                Text(r.title).font(NeemaFont.manrope(11, .bold)).foregroundColor(k.ink)
                Text(r.text).font(NeemaFont.manrope(11)).foregroundColor(k.sub)
                HStack {
                    Spacer()
                    Button(action: onFix) {
                        Text(r.button).font(NeemaFont.manrope(11, .bold)).foregroundColor(k.accent).padding(.horizontal, 7).frame(minHeight: 44)
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        .padding(.horizontal, 14).padding(.top, 10).padding(.bottom, 5)
        .background(RoundedRectangle(cornerRadius: 15).fill(k.card))
    }
}

/// Play / pause + scrubber for the call recording (AVPlayer). The player is
/// only built on the first tap of Play, so opening a call costs nothing.
private struct CallsRecordingPlayer: View {
    let url: String
    @StateObject private var p = RecordingPlayback()
    @Environment(\.neema) private var c

    var body: some View {
        let k = CallsColors.of(dark: c.isDark)
        if p.failed {
            CallsMessage(text: "Couldn’t play the recording.", error: true)
        } else {
            HStack(spacing: 8) {
                Button { p.toggle(url) } label: {
                    ZStack {
                        Circle().fill(k.active)
                        if p.buffering { ProgressView().progressViewStyle(.circular).tint(k.information).scaleEffect(0.6) }
                        else { Image(systemName: p.playing ? "pause.fill" : "play.fill").font(.system(size: 14, weight: .bold)).foregroundColor(k.information) }
                    }
                    .frame(width: 36, height: 36).frame(width: 44, height: 44).contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(p.playing ? "Pause" : "Play recording")
                Slider(value: Binding(get: { p.scrub >= 0 ? p.scrub : p.progress }, set: { p.scrub = $0 }), in: 0...1) { editing in if !editing { p.scrubDone() } }
                    .tint(k.information)
                Text(p.label).font(NeemaFont.manrope(11)).monospacedDigit().foregroundColor(k.sub).lineLimit(1)
            }
            .padding(.horizontal, 8).padding(.vertical, 4)
            .background(RoundedRectangle(cornerRadius: 15).fill(k.card))
            .onAppear { p.toggle(url) }
            .onDisappear { p.release() }
        }
    }
}


/// Why a call might not ring this phone like the web's take-over card, and the
/// one tap that fixes it. On iOS the app can only be told of a call while it
/// runs (the live socket; see PLAN — pushes land with the backend's PushKit
/// support), so what matters is that notifications are allowed: a ringing
/// call then alerts from the background with CallKit.
struct CallReadiness: Equatable {
    enum Missing: Equatable { case notifications, microphone }
    var missing: Missing?
    var ready: Bool { missing == nil }
    static let ready = CallReadiness(missing: nil)

    static func of() async -> CallReadiness {
        let s = await UNUserNotificationCenter.current().notificationSettings()
        let notifs = s.authorizationStatus == .authorized || s.authorizationStatus == .provisional || s.authorizationStatus == .ephemeral
        let mic = AVAudioApplication.shared.recordPermission != .denied
        return CallReadiness(missing: !notifs ? .notifications : (!mic ? .microphone : nil))
    }

    var title: String {
        switch missing {
        case .microphone: return "Calls can't use the microphone"
        default: return "Calls can't ring in the background"
        }
    }
    var text: String {
        switch missing {
        case .microphone: return "Allow the microphone so you can be heard on a WhatsApp call."
        default: return "Turn on notifications so a WhatsApp call rings this phone when Neema isn't open."
        }
    }
    var button: String { missing == .microphone ? "Allow" : "Turn on" }

    /// Asks once if never asked; otherwise the Settings page is the only way.
    @MainActor func fix() async {
        let center = UNUserNotificationCenter.current()
        let s = await center.notificationSettings()
        if missing == .notifications && s.authorizationStatus == .notDetermined {
            _ = try? await center.requestAuthorization(options: [.alert, .sound, .badge])
            return
        }
        if let url = URL(string: UIApplication.openSettingsURLString) { UIApplication.shared.open(url, options: [:], completionHandler: nil) }
    }
}

@MainActor
private final class RecordingPlayback: ObservableObject {
    @Published var playing = false
    @Published var buffering = false
    @Published var failed = false
    @Published var pos: Double = 0
    @Published var dur: Double = 0
    @Published var scrub: Double = -1
    private var player: AVPlayer?
    private var ticker: Any?
    private var endObserver: Any?

    var progress: Double { dur > 0 ? pos / dur : 0 }
    var label: String { dur > 0 ? "\(fmt(pos)) / \(fmt(dur))" : fmt(pos) }
    private func fmt(_ s: Double) -> String { let t = Int(s); return "\(t / 60):" + String(format: "%02d", t % 60) }

    func toggle(_ url: String) {
        if player == nil {
            guard let u = URL(string: url) else { failed = true; return }
            let item = AVPlayerItem(url: u)
            let pl = AVPlayer(playerItem: item)
            player = pl
            try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .spokenAudio)
            try? AVAudioSession.sharedInstance().setActive(true)
            ticker = pl.addPeriodicTimeObserver(forInterval: CMTime(seconds: 0.25, preferredTimescale: 600), queue: .main) { [weak self] t in
                MainActor.assumeIsolated {   // queue: .main — say so to the compiler
                    guard let self = self else { return }
                    self.pos = t.seconds.isFinite ? t.seconds : 0
                    let d = item.duration.seconds
                    if d.isFinite && d > 0 { self.dur = d }
                    self.buffering = pl.timeControlStatus == .waitingToPlayAtSpecifiedRate
                    if item.status == .failed { self.failed = true; self.playing = false }
                }
            }
            endObserver = NotificationCenter.default.addObserver(forName: .AVPlayerItemDidPlayToEndTime, object: item, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated {   // queue: .main — say so to the compiler
                    guard let self = self else { return }
                    self.player?.pause(); self.player?.seek(to: .zero); self.pos = 0; self.playing = false
                }
            }
            if pos > 0 { pl.seek(to: CMTime(seconds: pos, preferredTimescale: 600)) }
        }
        guard let pl = player else { return }
        if playing { pl.pause(); playing = false } else { pl.play(); playing = true }
    }

    func scrubDone() {
        if dur > 0 && scrub >= 0 {
            let to = scrub * dur
            player?.seek(to: CMTime(seconds: to, preferredTimescale: 600))
            pos = to
        }
        scrub = -1
    }

    func release() {
        player?.pause()
        if let t = ticker { player?.removeTimeObserver(t) }
        if let e = endObserver { NotificationCenter.default.removeObserver(e) }
        player = nil; ticker = nil; endObserver = nil
        playing = false
    }
}
