import SwiftUI
import Combine
import NeemaCore

// Port of components/views/CustomerJourney.tsx (Android CustomerJourney.kt):
// the conversation's Activity — key updates across the customer's channels,
// with this chat's read-only Hub payment evidence beside them — and the thread's
// payment strip. Nothing here acts on a payment.

/// The Sunrise inbox's inks (SunriseInbox.module.css), light and dark.
enum SunriseInk {
    static func ink(_ dark: Bool) -> Color { dark ? Color(hex: 0xF3FAF6) : Color(hex: 0x18332B) }
    static func mutedInk(_ dark: Bool) -> Color { dark ? Color(hex: 0xB2C7C2) : Color(hex: 0x536B63) }
    static func line(_ dark: Bool) -> Color { dark ? Color(hex: 0x314359) : Color(hex: 0xE4EBE6) }
    static func paper(_ dark: Bool) -> Color { dark ? Color(hex: 0x101B30) : Color.white }
    static func subtle(_ dark: Bool) -> Color { dark ? Color(hex: 0x1D2C41) : Color(hex: 0xF3F6F4) }
    static func teal(_ dark: Bool) -> Color { dark ? Color(hex: 0x57E8BC) : Color(hex: 0x007761) }
    static func amber(_ dark: Bool) -> Color { dark ? Color(hex: 0xFFBF60) : Color(hex: 0x9E4C00) }
    static func peach(_ dark: Bool) -> Color { dark ? Color(hex: 0x432F1D) : Color(hex: 0xFFF0D6) }
    /// `--journey-amber`: Neema's own rail and ring.
    static let journeyAmber = Color(hex: 0xF59E0C)
    static func neemaMarker(_ dark: Bool) -> Color { dark ? Color(hex: 0x362A22) : Color(hex: 0xFFF5E7) }
}

// ═══════════════════════════ Shared payment evidence ═══════════════════════════

/// SunriseInbox.tsx `usePayments` (Android `PaymentsViewModel`): one per app, read
/// only by a viewer who may see conversations AND orders, scoped to that agent,
/// and polled only while something shows it and the app is in front — every
/// 30 s while the desk is open (verify=true), every 180 s otherwise. Older Hub
/// pages are read only when staff ask.
@MainActor
final class PaymentsModel: ObservableObject {
    private static var models: [ObjectIdentifier: PaymentsModel] = [:]
    static func shared(_ app: AppModel) -> PaymentsModel {
        if let m = models[ObjectIdentifier(app)] { return m }
        let m = PaymentsModel(app: app)
        models[ObjectIdentifier(app)] = m
        return m
    }

    @Published private(set) var state = Payments.derive(nil, allowed: false)
    private weak var app: AppModel?
    private var page: Payments.Page?
    private var watchers = 0
    private var deskWatchers = 0
    private var loop: Task<Void, Never>?
    private var sequence = 0
    private var busy = false
    private var lastKey: String?
    private var cancellables: Set<AnyCancellable> = []
    private var fgSub: NeemaCore.Subscription?

    private init(app: AppModel) {
        self.app = app
        app.$access.sink { [weak self] _ in Task { @MainActor in self?.restart() } }.store(in: &cancellables)
        app.$session.sink { [weak self] _ in Task { @MainActor in self?.restart() } }.store(in: &cancellables)
        fgSub = app.container.foreground.observe { [weak self] _ in onMainActor { self?.restart() } }
    }

    /// The agent who may read payments now — nil without both permissions.
    var viewer: String? {
        guard let app = app, app.can(Perms.VIEW_CONVERSATIONS), app.can(Perms.VIEW_ORDERS) else { return nil }
        return app.session?.agentId
    }

    func onShown(desk: Bool = false) { watchers += 1; if desk { deskWatchers += 1 }; restart() }
    func onHidden(desk: Bool = false) { watchers -= 1; if desk { deskWatchers -= 1 }; restart() }

    private func publish() {
        let v = viewer
        let next = Payments.derive(v != nil && page?.agent == v ? page : nil, allowed: v != nil)
        if next != state { state = next }
    }

    private func restart() {
        let agent = viewer
        let live = watchers > 0 && (app?.container.foreground.value ?? false)
        let desk = deskWatchers > 0
        let key = "\(agent ?? "-")|\(live)|\(desk)"
        if key == lastKey { publish(); return }
        lastKey = key
        loop?.cancel(); loop = nil
        guard let agent = agent else { sequence += 1; page = nil; busy = false; publish(); return }
        publish()
        guard live else { return }
        loop = Task { [weak self] in
            while !Task.isCancelled {
                guard let self = self else { return }
                if !self.busy { await self.read(agent: agent, verify: desk, previous: nil) }
                try? await Task.sleep(nanoseconds: (desk ? 30 : 180) * 1_000_000_000)
            }
        }
    }

    /// Re-read the first page now (Retry / Refresh).
    func refresh() {
        guard let agent = viewer else { return }
        let desk = deskWatchers > 0
        Task { await read(agent: agent, verify: desk, previous: nil) }
    }

    /// Staff asked for the next older page of Hub orders.
    func moreOrders() {
        guard let current = page, current.before != nil, !current.loading, current.agent == viewer else { return }
        let desk = deskWatchers > 0
        Task { await read(agent: current.agent, verify: desk, previous: current) }
    }

    private func read(agent: String, verify: Bool, previous: Payments.Page?) async {
        guard let app = app else { return }
        sequence += 1
        let request = sequence
        busy = true
        page?.loading = true
        publish()
        do {
            let got = try await app.container.api.conversations.paymentReview(verify: verify, before: previous?.before)
            guard request == sequence else { return }
            page = Payments.Page.merged(agent: agent, previous: previous, got: got)
        } catch {
            // Do not display a stale approval after a failure or an access change.
            if request == sequence { page = Payments.Page.failed(agent: agent) }
        }
        if request == sequence { busy = false }
        publish()
    }
}

/// Registers a payments viewer for as long as the view is on screen.
private struct PaymentsWatcher: ViewModifier {
    let model: PaymentsModel
    let desk: Bool
    func body(content: Content) -> some View {
        content.onAppear { model.onShown(desk: desk) }.onDisappear { model.onHidden(desk: desk) }
    }
}

extension View {
    func watchingPayments(_ model: PaymentsModel, desk: Bool = false) -> some View { modifier(PaymentsWatcher(model: model, desk: desk)) }
}

// ═══════════════════════════ The journey ledger ═══════════════════════════

/// The person-scoped ledger (GET …/activity?level=customer), read on open and each
/// minute while shown and in front. One per chat view: a slow answer for the
/// previous chat never lands in the next customer's Activity.
@MainActor
final class JourneyModel: ObservableObject {
    struct Ledger: Equatable {
        var events: [ActivityEvent]
        var ordersVisible: Bool
        var failed = false
    }
    /// nil while the first read is in flight.
    @Published private(set) var ledger: Ledger?
    private let api: NeemaApi
    private let conversationId: String
    private let foreground: Watched<Bool>
    private var loop: Task<Void, Never>?
    private var fgSub: NeemaCore.Subscription?
    private var shown = false

    init(api: NeemaApi, conversationId: String, foreground: Watched<Bool>) {
        self.api = api; self.conversationId = conversationId; self.foreground = foreground
        fgSub = foreground.observe { [weak self] _ in onMainActor { self?.restart() } }
    }

    func onShown() { shown = true; restart() }
    func onHidden() { shown = false; restart() }
    func retry() { ledger = nil; loop?.cancel(); loop = nil; restart(force: true) }

    private func restart(force: Bool = false) {
        let live = shown && foreground.value
        if !live { loop?.cancel(); loop = nil; return }
        if loop != nil && !force { return }
        loop = Task { [weak self] in
            while !Task.isCancelled {
                await self?.load()
                try? await Task.sleep(nanoseconds: 60_000_000_000)
            }
        }
    }

    private func load() async {
        do {
            let r = try await api.conversations.journey(id: conversationId)
            if Task.isCancelled { return }
            ledger = Ledger(events: r.events, ordersVisible: r.ordersVisible == true)
        } catch {
            if Task.isCancelled { return }
            ledger = Ledger(events: [], ordersVisible: false, failed: true)
        }
    }
}

/// The Activity panel. `closeLabel` says where closing goes ("Close activity" beside
/// the thread, "Back to chat" on a phone); `onOpenChat` opens another of the
/// customer's chats from "View chat" — the open chat's own link just closes.
struct CustomerJourneyView: View {
    let conversation: Conversation
    let onClose: () -> Void
    let onOpenChat: (String) -> Void
    var closeLabel: String = "Back to chat"
    @EnvironmentObject private var app: AppModel

    var body: some View {
        CustomerJourneyBody(payments: PaymentsModel.shared(app),
                            journey: JourneyModel(api: app.container.api, conversationId: conversation.id, foreground: app.container.foreground),
                            conversation: conversation, onClose: onClose, onOpenChat: onOpenChat, closeLabel: closeLabel)
            .id([conversation.id, conversation.personId ?? "", app.session?.agentId ?? "", PaymentsModel.shared(app).viewer ?? ""].joined(separator: "|"))
    }
}

private struct CustomerJourneyBody: View {
    @ObservedObject var payments: PaymentsModel
    @StateObject var journey: JourneyModel
    let conversation: Conversation
    let onClose: () -> Void
    let onOpenChat: (String) -> Void
    let closeLabel: String
    @Environment(\.neema) private var c
    @Environment(\.openURL) private var openURL

    init(payments: PaymentsModel, journey: @autoclosure @escaping () -> JourneyModel, conversation: Conversation,
         onClose: @escaping () -> Void, onOpenChat: @escaping (String) -> Void, closeLabel: String) {
        self.payments = payments
        _journey = StateObject(wrappedValue: journey())
        self.conversation = conversation; self.onClose = onClose; self.onOpenChat = onOpenChat; self.closeLabel = closeLabel
    }

    var body: some View {
        let dark = c.isDark
        let pay = payments.state
        let ledger = journey.ledger
        let ordersAllowed = pay.allowed && ledger?.ordersVisible == true
        let evidence = pay.forThread(id: conversation.id, person: conversation.personId)
        let entries = CustomerJourney.entries(ledger?.events ?? [], evidence, ordersAllowed: ordersAllowed)
        let loading = ledger == nil
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text("Activity").font(NeemaFont.manrope(ChatType.name, .extrabold)).foregroundColor(SunriseInk.ink(dark)).accessibilityAddTraits(.isHeader)
                Spacer()
                JourneyLinkButton(text: closeLabel, action: onClose)
            }
            .padding(.leading, 15).padding(.trailing, 6).padding(.vertical, 4)
            FlowLine(spacing: 14) {
                Text("Key updates across channels").font(NeemaFont.manrope(ChatType.text)).foregroundColor(SunriseInk.mutedInk(dark))
                if ledger?.failed == true { JourneyLinkButton(text: "Activity unavailable · Retry") { journey.retry() } }
                if loading { Text("Loading activity…").font(NeemaFont.manrope(ChatType.text)).foregroundColor(SunriseInk.mutedInk(dark)) }
                if pay.allowed && pay.error {
                    Text("Payment records unavailable").font(NeemaFont.manrope(ChatType.text)).foregroundColor(SunriseInk.mutedInk(dark))
                } else if pay.allowed && pay.partial {
                    Text("Payment list incomplete").font(NeemaFont.manrope(ChatType.text)).foregroundColor(SunriseInk.mutedInk(dark))
                }
            }
            .padding(.horizontal, 16).padding(.bottom, 10)
            Rectangle().fill(SunriseInk.line(dark)).frame(height: 1)
            if entries.isEmpty && !loading {
                Text("No activity recorded yet.").font(NeemaFont.manrope(ChatType.text)).foregroundColor(SunriseInk.mutedInk(dark)).padding(16)
            }
            // Newest at the bottom: the ledger opens at its end, as on the web.
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 0) {
                        ForEach(Array(entries.enumerated()), id: \.element.key) { i, entry in
                            let at = entry.at.flatMap { InboxEvidence.millis($0) != nil ? $0 : nil }
                            if let at = at, i == 0 || Fmt.dayLabel(entries[i - 1].at) != Fmt.dayLabel(at) {
                                Text(Fmt.dayLabel(at)).font(NeemaFont.manrope(ChatType.text, .bold)).foregroundColor(SunriseInk.mutedInk(dark))
                                    .padding(.vertical, 10).accessibilityAddTraits(.isHeader)
                            }
                            JourneyRow(entry: entry, at: at, last: i == entries.count - 1, ordersAllowed: ordersAllowed,
                                       conversationId: conversation.id, onOpenURL: openHref, onClose: onClose, onOpenChat: onOpenChat)
                                .id(entry.key)
                        }
                    }
                    .padding(.horizontal, 12).padding(.top, 10).padding(.bottom, 15)
                }
                .onChange(of: entries.map(\.key)) { _, keys in
                    if let last = keys.last { proxy.scrollTo(last, anchor: .bottom) }
                }
                .onAppear { if let last = entries.last { proxy.scrollTo(last.key, anchor: .bottom) } }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .background(SunriseInk.paper(dark))
        .watchingPayments(payments)
        .onAppear { journey.onShown() }
        .onDisappear { journey.onHidden() }
    }

    private func openHref(_ href: String) { if let u = URL(string: href) { openURL(u) } }
}

private struct JourneyRow: View {
    let entry: JourneyEntry
    let at: String?
    let last: Bool
    let ordersAllowed: Bool
    let conversationId: String
    let onOpenURL: (String) -> Void
    let onClose: () -> Void
    let onOpenChat: (String) -> Void
    @State private var detailsOpen = false
    @Environment(\.neema) private var c

    var body: some View {
        let dark = c.isDark
        let event = entry.event
        let pay = entry.evidence
        let fromNeema = event?.actor == "neema"
        let paid = !(pay?.order ?? "").isEmpty
        let customerHref = ordersAllowed && event?.kind == "website_handoff" ? InboxEvidence.hubRecordHref(.customer, event?.hubCustomerId) : nil
        let orderHref = ordersAllowed && event?.kind == "order" ? InboxEvidence.hubRecordHref(.order, event?.hubOrderId) : nil
        let source = event?.sourceConversationId ?? ((pay?.claimId ?? "").isEmpty ? nil : pay?.conversationId)
        let ink: Color = pay != nil ? (paid ? SunriseInk.teal(dark) : SunriseInk.amber(dark)) : fromNeema ? SunriseInk.amber(dark) : SunriseInk.ink(dark)
        HStack(alignment: .top, spacing: 9) {
            Text(at.map { Fmt.time($0) } ?? "—").font(NeemaFont.manrope(ChatType.text)).monospacedDigit().foregroundColor(SunriseInk.mutedInk(dark))
                .frame(width: 56, alignment: .leading).padding(.top, 7)
            ZStack(alignment: .top) {
                if !last {
                    Rectangle().fill(fromNeema ? SunriseInk.journeyAmber : SunriseInk.teal(dark)).frame(width: 2).padding(.top, 34).padding(.bottom, -22)
                }
                ZStack {
                    Circle().fill(fromNeema ? SunriseInk.neemaMarker(dark) : SunriseInk.subtle(dark))
                    if fromNeema { Circle().stroke(SunriseInk.journeyAmber, lineWidth: 1.5) }
                    Image(systemName: fromNeema ? "sparkles" : pay != nil ? (paid ? "checkmark.seal" : "clock") : "clock.arrow.circlepath")
                        .font(.system(size: 11)).foregroundColor(fromNeema ? SunriseInk.amber(dark) : SunriseInk.teal(dark))
                }
                .frame(width: 28, height: 28)
            }
            .frame(width: 28)
            VStack(alignment: .leading, spacing: 4) {
                if let e = event {
                    let title = (e.kind == "order" ? "Order history · " : "") + e.label + ((e.count ?? 1) > 1 ? " ×\(e.count!)" : "")
                    Text(title).font(NeemaFont.manrope(ChatType.name, .bold)).foregroundColor(ink)
                        .accessibilityLabel(fromNeema ? "Neema · " + title : title)
                    if let d = e.detail, !d.isEmpty { Text(d).font(NeemaFont.manrope(ChatType.text)).lineSpacing(3).foregroundColor(SunriseInk.mutedInk(dark)) }
                    if let h = customerHref { JourneyArrowLink(text: "Hub customer #\(e.hubCustomerId ?? 0)") { onOpenURL(h) } }
                    if let h = orderHref {
                        JourneyArrowLink(text: "Hub order " + ((e.hubOrderNumber ?? "").isEmpty ? "#\(e.hubOrderId ?? 0)" : e.hubOrderNumber!)) { onOpenURL(h) }
                    }
                }
                if let p = pay {
                    Text(paid ? "Staff confirmed in Hub" : "Customer reported payment").font(NeemaFont.manrope(ChatType.text, .bold)).foregroundColor(ink)
                    if InboxEvidence.hubOrderHref(p) != nil {
                        let amount = paid ? [p.currency, p.amount].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " ") : ""
                        HStack(spacing: 0) {
                            HubOrderLinkView(row: p, onOpenURL: onOpenURL, color: ink)
                            if !amount.isEmpty { Text(" · " + amount).font(NeemaFont.manrope(ChatType.text)).foregroundColor(ink) }
                        }
                    } else {
                        Text(InboxEvidence.description(p)).font(NeemaFont.manrope(ChatType.text)).foregroundColor(ink)
                    }
                    if paid {
                        Button { detailsOpen.toggle() } label: {
                            Text("Review details").font(NeemaFont.manrope(ChatType.text, .semibold)).foregroundColor(ink)
                        }
                        .buttonStyle(.plain).padding(.top, 3)
                        .accessibilityHint(detailsOpen ? "Hides the details" : "Shows the details")
                        if detailsOpen { EvidenceDetailView(row: p, onOpenURL: onOpenURL, compact: true) }
                    }
                }
                if let s = source {
                    JourneyArrowLink(text: "View chat") { if s == conversationId { onClose() } else { onOpenChat(s) } }
                }
            }
            .padding(.horizontal, pay != nil ? 14 : 0)
            .padding(.vertical, pay != nil ? 11 : 0)
            .padding(.top, pay != nil ? 0 : 4)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(pay != nil ? RoundedRectangle(cornerRadius: 10).fill(paid ? SunriseInk.subtle(dark) : SunriseInk.peach(dark)) : nil)
        }
        .padding(.top, 8).padding(.bottom, 14)
    }
}

/// A short wrapping row of items (the web's `flex-wrap` scope line).
private struct FlowLine<Content: View>: View {
    let spacing: CGFloat
    @ViewBuilder let content: () -> Content
    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: spacing) { content() }
            VStack(alignment: .leading, spacing: 4) { content() }
        }
    }
}

struct JourneyLinkButton: View {
    let text: String
    let action: () -> Void
    @Environment(\.neema) private var c
    var body: some View {
        Button(action: action) {
            Text(text).font(NeemaFont.manrope(ChatType.text, .semibold)).foregroundColor(SunriseInk.teal(c.isDark))
                .frame(minHeight: 36).padding(.horizontal, 6)
        }
        .buttonStyle(.plain)
    }
}

private struct JourneyArrowLink: View {
    let text: String
    let action: () -> Void
    @Environment(\.neema) private var c
    var body: some View {
        Button(action: action) {
            HStack(spacing: 4) {
                Text(text).font(NeemaFont.manrope(ChatType.text, .bold)).underline()
                Image(systemName: "arrow.up.right").font(.system(size: 9, weight: .semibold))
            }
            .foregroundColor(SunriseInk.teal(c.isDark))
            .frame(minHeight: 24)
        }
        .buttonStyle(.plain)
        .padding(.top, 1)
    }
}

/// `HubOrderLink`: a confirmed order's receipt, or the verified order a report names,
/// opened in the Hub by its numeric id; without a verified id it is plain text.
struct HubOrderLinkView: View {
    let row: PaymentEvidence
    let onOpenURL: (String) -> Void
    var color: Color? = nil
    @Environment(\.neema) private var c
    var body: some View {
        let href = (row.order ?? "").isEmpty ? InboxEvidence.hubOrderHref(row) : InboxEvidence.hubReceiptHref(row)
        let label = InboxEvidence.orderLabel(row)
        if let href = href {
            Button { onOpenURL(href) } label: {
                HStack(spacing: 6) {
                    Text(label).font(NeemaFont.manrope(ChatType.text, .bold)).underline()
                    Image(systemName: "arrow.up.forward.square").font(.system(size: 10))
                }
                .foregroundColor(color ?? SunriseInk.teal(c.isDark))
                .frame(minHeight: 36)
            }
            .buttonStyle(.plain)
            .accessibilityLabel(label + " · Open order in Hub")
        } else {
            Text(label).font(NeemaFont.manrope(ChatType.text, .bold)).foregroundColor(SunriseInk.ink(c.isDark))
        }
    }
}

/// `EvidenceDetail`: what the customer said or which order, beside what the Hub says about it.
struct EvidenceDetailView: View {
    let row: PaymentEvidence
    let onOpenURL: (String) -> Void
    var compact = false
    @Environment(\.neema) private var c

    var body: some View {
        let dark = c.isDark
        let size: CGFloat = ChatType.text
        let order = !(row.order ?? "").isEmpty
        let columns = [GridItem(.adaptive(minimum: 160), spacing: 10, alignment: .topLeading)]
        LazyVGrid(columns: columns, alignment: .leading, spacing: 10) {
            VStack(alignment: .leading, spacing: 4) {
                heading("bubble.left", order ? "Order" : "Customer message")
                if order { HubOrderLinkView(row: row, onOpenURL: onOpenURL) }
                else { para(row.quote.flatMap { $0.isEmpty ? nil : $0 } ?? "No exact message linked. Check the conversation.", size) }
                if order { para("Total \(row.currency ?? "") \(row.amount ?? "")" + ((row.fulfillment ?? "").isEmpty ? "" : " · " + row.fulfillment!), size) }
            }
            VStack(alignment: .leading, spacing: 4) {
                heading("building.columns", "Hub status")
                para(InboxEvidence.hubStatus(row), size)
                if order {
                    Text([row.currency, row.confirmedAmount ?? row.amount].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " "))
                        .font(NeemaFont.manrope(size)).foregroundColor(SunriseInk.mutedInk(dark))
                } else if !(row.reference ?? "").isEmpty {
                    HubOrderLinkView(row: row, onOpenURL: onOpenURL)
                } else {
                    Text(InboxEvidence.description(row)).font(NeemaFont.manrope(size)).foregroundColor(SunriseInk.mutedInk(dark))
                }
                if row.reviewState == "partial" {
                    para("\(row.currency ?? "") \(row.confirmedAmount ?? "") confirmed · Balance \(row.currency ?? "") \(row.balance ?? "")", size)
                }
                if let m = row.methods, !m.isEmpty { para(m.joined(separator: " + "), size) }
            }
        }
        .padding(.vertical, 9)
    }

    private func heading(_ icon: String, _ text: String) -> some View {
        HStack(spacing: 6) {
            Image(systemName: icon).font(.system(size: 10))
            Text(text).font(NeemaFont.manrope(ChatType.text, .bold))
        }
        .foregroundColor(SunriseInk.ink(c.isDark))
    }

    private func para(_ text: String, _ size: CGFloat) -> some View {
        Text(text).font(NeemaFont.manrope(size)).lineSpacing(3).foregroundColor(SunriseInk.ink(c.isDark))
    }
}

/// `ThreadPayments`: the strip above a chat with a payment report or a Hub-confirmed
/// order. Read-only: "Review" opens the evidence.
struct ThreadPaymentsView: View {
    let conversation: Conversation
    @EnvironmentObject private var app: AppModel
    var body: some View {
        ThreadPaymentsBody(payments: PaymentsModel.shared(app), conversation: conversation)
            .id(conversation.id)
    }
}

private struct ThreadPaymentsBody: View {
    @ObservedObject var payments: PaymentsModel
    let conversation: Conversation
    @State private var expanded = false
    @Environment(\.neema) private var c
    @Environment(\.openURL) private var openURL

    var body: some View {
        let dark = c.isDark
        let pay = payments.state
        let rows = pay.forThread(id: conversation.id, person: conversation.personId)
        Group {
            if let first = rows.first {
                let paid = !(first.order ?? "").isEmpty
                let tint = paid ? SunriseInk.teal(dark) : SunriseInk.amber(dark)
                VStack(spacing: 0) {
                    Button { withAnimation(.easeOut(duration: 0.15)) { expanded.toggle() } } label: {
                        HStack(spacing: 8) {
                            Image(systemName: paid ? "checkmark.seal" : "clock").font(.system(size: 12))
                            VStack(alignment: .leading, spacing: 1) {
                                Text(paid ? "Hub confirmed · \(first.order ?? "")" : "Payment reported · \(InboxEvidence.hubStatus(first))")
                                    .font(NeemaFont.manrope(ChatType.text, .semibold))
                                if pay.partial { Text("Partial list").font(NeemaFont.manrope(ChatType.text)) }
                            }
                            Spacer(minLength: 4)
                            Text((expanded ? "Close" : "Review") + (rows.count > 1 ? " (\(rows.count))" : "")).font(NeemaFont.manrope(ChatType.text, .bold))
                            Image(systemName: "chevron.down").font(.system(size: 9, weight: .semibold)).rotationEffect(.degrees(expanded ? 180 : 0))
                        }
                        .foregroundColor(tint)
                        .padding(.horizontal, 14).padding(.vertical, 9)
                        .frame(minHeight: 40)
                        .background(paid ? SunriseInk.subtle(dark) : SunriseInk.peach(dark))
                    }
                    .buttonStyle(.plain)
                    if expanded {
                        ScrollView {
                            VStack(alignment: .leading, spacing: 0) {
                                ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                                    VStack(alignment: .leading, spacing: 0) {
                                        Text(Fmt.dateTime(row.at)).font(NeemaFont.manrope(ChatType.text, .semibold)).foregroundColor(SunriseInk.mutedInk(dark))
                                        EvidenceDetailView(row: row) { href in if let u = URL(string: href) { openURL(u) } }
                                    }
                                    .padding(.horizontal, 16).padding(.vertical, 11)
                                    Rectangle().fill(SunriseInk.line(dark)).frame(height: 1)
                                }
                            }
                        }
                        .frame(maxHeight: 260)
                    }
                }
                .background(SunriseInk.paper(dark))
            }
        }
        .watchingPayments(payments)
    }
}
