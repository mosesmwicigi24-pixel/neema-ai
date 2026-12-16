import SwiftUI
import NeemaCore

// Port of SunriseInbox.tsx `PaymentList` / `PaymentRow` (Android PaymentReview.kt):
// the Inbox's Pending and Paid queues. Hub status is read-only. Staff with
// order management access may link a report to an existing suggested order.

private let deskFormatter: DateFormatter = {
    let f = DateFormatter()
    f.locale = Locale(identifier: "en_GB")
    f.timeZone = TimeZone(identifier: "Africa/Nairobi")
    f.dateFormat = "d MMM, HH:mm"
    return f
}()

/// "8 Dec, 10:00 EAT" — always Nairobi time, as on the web desk.
func deskStamp(_ at: String?) -> String {
    guard let ms = InboxEvidence.millis(at) else { return "Time unavailable" }
    return deskFormatter.string(from: Date(timeIntervalSince1970: TimeInterval(ms) / 1000)) + " EAT"
}

/// The desk for one queue: `paid` = staff-confirmed Hub orders, else customers'
/// payment reports. `onOpen` opens a chat (with its profile when `profile`).
struct PaymentReviewDesk: View {
    let paid: Bool
    let onOpen: (_ conversationId: String, _ profile: Bool) -> Void
    var channel: String = "all"
    @EnvironmentObject private var app: AppModel

    var body: some View {
        PaymentReviewDeskBody(payments: PaymentsModel.shared(app), paid: paid, onOpen: onOpen, channel: channel)
            .id(paid)
    }
}

private struct PaymentReviewDeskBody: View {
    @ObservedObject var payments: PaymentsModel
    let paid: Bool
    let onOpen: (String, Bool) -> Void
    let channel: String
    @State private var sort: PaymentSort
    @State private var search = ""
    @State private var searching = false
    @State private var closedOpen = false
    @Environment(\.neema) private var c
    @Environment(\.openURL) private var openURL

    @EnvironmentObject private var app: AppModel

    init(payments: PaymentsModel, paid: Bool, onOpen: @escaping (String, Bool) -> Void, channel: String) {
        self.payments = payments; self.paid = paid; self.onOpen = onOpen; self.channel = channel
        _sort = State(initialValue: paid ? .dispatch : .newest)
    }

    var body: some View {
        let dark = c.isDark
        let pay = payments.state
        let rows = InboxEvidence.sort((paid ? pay.paid : pay.pending).filter { InboxEvidence.matches($0, term: search, channel: channel) }, sort)
        let closed = pay.closed.filter { InboxEvidence.matches($0, term: search, channel: channel) }
            .sorted { (InboxEvidence.millis($0.at) ?? Int64.min) > (InboxEvidence.millis($1.at) ?? Int64.min) }
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 0) {
                HStack(spacing: 8) {
                    Text(caption(pay, count: rows.count)).font(NeemaFont.manrope(ChatType.text, .medium)).foregroundColor(SunriseInk.mutedInk(dark))
                        .padding(.vertical, 5)
                    Spacer(minLength: 4)
                    Button { sort = sort.next(paid: paid) } label: {
                        HStack(spacing: 6) {
                            Image(systemName: "arrow.up.arrow.down").font(.system(size: 10))
                            Text(sort.label).font(NeemaFont.manrope(ChatType.text, .semibold))
                        }
                        .foregroundColor(SunriseInk.teal(dark)).frame(minHeight: 36)
                    }
                    .buttonStyle(.plain)
                    .accessibilityHint("Changes the order")
                    Button { if searching { search = ""; searching = false } else { searching = true } } label: {
                        Image(systemName: "magnifyingglass").foregroundColor(SunriseInk.teal(dark)).frame(width: 40, height: 40)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("Search name or order")
                }
                .frame(minHeight: 40)
                if searching || !search.isEmpty {
                    SmallInput(value: $search, placeholder: "Search name or order").padding(.bottom, 8)
                }
                if pay.more || (!pay.loading && (pay.incomplete || pay.error)) {
                    HStack(spacing: 14) {
                        if !pay.loading && (pay.incomplete || pay.error) {
                            Text(warning(pay)).font(NeemaFont.manrope(ChatType.text)).foregroundColor(SunriseInk.mutedInk(dark))
                            JourneyLinkButton(text: (pay.unchecked ?? 0) > 0 ? "Refresh" : "Retry") { payments.refresh() }
                        }
                        if pay.more {
                            Button { payments.moreOrders() } label: {
                                HStack(spacing: 6) {
                                    Image(systemName: "clock.arrow.circlepath").font(.system(size: 10))
                                    Text("Check older Hub orders").font(NeemaFont.manrope(ChatType.text, .semibold))
                                }
                                .foregroundColor(SunriseInk.teal(dark)).frame(minHeight: 36)
                            }
                            .buttonStyle(.plain)
                            .disabled(pay.loading)
                            .opacity(pay.loading ? 0.65 : 1)
                        }
                    }
                    .padding(.bottom, 3)
                }
                if rows.isEmpty && !pay.more && !pay.incomplete && !pay.loading && !pay.error {
                    Text("No matching \(paid ? "staff-confirmed payments" : "payment claims").")
                        .font(NeemaFont.manrope(ChatType.text, .medium)).foregroundColor(SunriseInk.mutedInk(dark))
                        .frame(maxWidth: .infinity).padding(.vertical, 25)
                }
                ForEach(rows, id: \.self) { PaymentRowView(row: $0, onOpen: onOpen, onOpenURL: openHref, linkReport: linkReport) }
                if !paid && !closed.isEmpty {
                    Rectangle().fill(SunriseInk.line(dark)).frame(height: 1)
                    DisclosureLine(text: "Cancelled and refunded reports (\(closed.count))", open: closedOpen) { closedOpen.toggle() }
                    if closedOpen { ForEach(closed, id: \.self) { PaymentRowView(row: $0, onOpen: onOpen, onOpenURL: openHref, linkReport: linkReport) } }
                }
            }
            .padding(.horizontal, 16).padding(.bottom, 18)
        }
        .background(SunriseInk.paper(dark))
        .watchingPayments(payments, desk: true)
    }

    private func caption(_ pay: Payments, count: Int) -> String {
        if pay.error { return "Unavailable" }
        if pay.loading { return "Checking Hub…" }
        return (paid ? "Confirmed in Hub" : "Payment reports") + " · \(count)" + (pay.incomplete || pay.more ? " · Partial list" : "")
    }

    private func warning(_ pay: Payments) -> String {
        if pay.error { return "Couldn’t load payment records." }
        if let u = pay.unchecked, u > 0 { return "\(u) " + (u == 1 ? "Hub order still to check" : "Hub orders still to check") }
        return "Some orders couldn’t be verified."
    }

    private func linkReport(_ claim: String, _ order: Int64, _ previous: Int64?) async throws {
        try await app.container.api.conversations.linkPayment(claim: claim, order: order, previous: previous)
        payments.refresh()
    }

    private func openHref(_ href: String) { if let u = URL(string: href) { openURL(u) } }
}

private struct DisclosureLine: View {
    let text: String
    let open: Bool
    let toggle: () -> Void
    @Environment(\.neema) private var c
    var body: some View {
        Button(action: toggle) {
            HStack(spacing: 5) {
                Image(systemName: "chevron.down").font(.system(size: 9, weight: .semibold)).rotationEffect(.degrees(open ? 0 : -90))
                Text(text).font(NeemaFont.manrope(ChatType.text, .semibold))
            }
            .foregroundColor(SunriseInk.teal(c.isDark)).frame(minHeight: 44)
        }
        .buttonStyle(.plain)
    }
}

private struct StateChip: View {
    let icon: String
    let text: String
    let fg: Color
    let bg: Color
    var body: some View {
        HStack(spacing: 4) {
            Image(systemName: icon).font(.system(size: 9))
            Text(text).font(NeemaFont.manrope(ChatType.text, .semibold))
        }
        .foregroundColor(fg)
        .padding(.horizontal, 8).padding(.vertical, 5)
        .background(RoundedRectangle(cornerRadius: 7).fill(bg))
    }
}

private struct RowAction: View {
    let icon: String
    let text: String
    var label: String? = nil
    let action: () -> Void
    @Environment(\.neema) private var c
    var body: some View {
        Button(action: action) {
            HStack(spacing: 5) {
                Image(systemName: icon).font(.system(size: 11))
                Text(text).font(NeemaFont.manrope(ChatType.text, .semibold))
            }
            .foregroundColor(SunriseInk.teal(c.isDark)).frame(minHeight: 40).padding(.horizontal, 4)
        }
        .buttonStyle(.plain)
        .accessibilityLabel(label ?? text)
    }
}

/// One report or one confirmed order with its Hub evidence, as `PaymentRow` lays it out.
private struct PaymentRowView: View {
    let row: PaymentEvidence
    let onOpen: (String, Bool) -> Void
    let onOpenURL: (String) -> Void
    @State private var reportsOpen = false
    @State private var sheet: PaymentQueueSheet?
    let linkReport: (String, Int64, Int64?) async throws -> Void
    @Environment(\.neema) private var c

    var body: some View {
        let dark = c.isDark
        let name = (row.name ?? "").isEmpty ? "Customer" : row.name!
        let ref = !(row.order ?? "").isEmpty ? row.order : (!(row.reference ?? "").isEmpty ? row.reference : nil)
        let paid = !(row.order ?? "").isEmpty && (row.reviewState ?? "").isEmpty
        let partial = row.reviewState == "partial"
        let closed = InboxEvidence.closedReport(row)
        let reported = row.reports?.first?.at ?? row.at
        VStack(alignment: .leading, spacing: 0) {
            Rectangle().fill(SunriseInk.line(dark)).frame(height: 1)
            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 11) {
                    ZStack(alignment: .bottomTrailing) {
                        AvatarView(name: name, url: row.avatarUrl, size: 40)
                        ChannelBadge(channel: row.channel, size: 14)
                    }
                    VStack(alignment: .leading, spacing: 3) {
                        Text(name).font(NeemaFont.manrope(ChatType.name, .bold)).foregroundColor(SunriseInk.ink(dark))
                        HStack(spacing: 8) {
                            if let iso = row.countryIso?.trimmingCharacters(in: .whitespaces).uppercased(), iso.count == 2, iso.allSatisfy({ $0.isLetter }) {
                                Text(Fmt.flagEmoji(iso) + " " + Fmt.countryName(iso)).font(NeemaFont.manrope(ChatType.text)).foregroundColor(SunriseInk.mutedInk(dark))
                            }
                            HStack(spacing: 5) {
                                Image(systemName: "calendar").font(.system(size: 9))
                                Text(deskStamp(reported)).font(NeemaFont.manrope(ChatType.text)).monospacedDigit()
                            }
                            .foregroundColor(SunriseInk.mutedInk(dark))
                            .accessibilityElement(children: .combine)
                            .accessibilityLabel((!(row.reports ?? []).isEmpty || !paid ? "Reported " : "Confirmed ") + deskStamp(reported))
                        }
                    }
                    Spacer(minLength: 4)
                    RowAction(icon: "person", text: "Profile", label: "Profile for " + name) { onOpen(row.conversationId, true) }
                }
                line(paid ? "doc.text" : ref != nil ? "shippingbox" : "magnifyingglass") {
                    if ref != nil { HubOrderLinkView(row: row, onOpenURL: onOpenURL) }
                    else { Text("Which order was paid?").font(NeemaFont.manrope(ChatType.text, .bold)).foregroundColor(SunriseInk.ink(dark)) }
                    if !(row.amount ?? "").isEmpty && (!paid || row.confirmedAmount != nil) {
                        Text("Total " + InboxEvidence.amount(row.currency, row.amount)).font(NeemaFont.manrope(ChatType.text)).foregroundColor(SunriseInk.mutedInk(dark))
                    }
                    if ref == nil {
                        Text((row.suggestions ?? []).isEmpty ? "No matching order found." : "Check the receipt before linking.")
                            .font(NeemaFont.manrope(ChatType.text)).foregroundColor(SunriseInk.mutedInk(dark))
                    }
                }
                if let q = row.quote, !q.isEmpty {
                    line("bubble.left") { Text(q).font(NeemaFont.manrope(ChatType.text)).lineSpacing(3).foregroundColor(SunriseInk.ink(dark)) }
                }
                if paid || partial {
                    line("wallet.pass") {
                        Text(InboxEvidence.amount(row.currency, partial ? row.confirmedAmount : (row.confirmedAmount ?? row.amount)) + " confirmed")
                            .font(NeemaFont.manrope(ChatType.text, .bold)).foregroundColor(SunriseInk.ink(dark))
                        let methods = (row.methods ?? []).joined(separator: " + ")
                        let when = partial ? row.confirmedAt.map(deskStamp) : deskStamp(row.at)
                        let text = [methods.isEmpty ? nil : methods, when].compactMap { $0 }.joined(separator: " · ")
                        if !text.isEmpty { Text(text).font(NeemaFont.manrope(ChatType.text)).foregroundColor(SunriseInk.mutedInk(dark)) }
                        if partial, let b = row.balance, !b.isEmpty {
                            Text("Balance " + InboxEvidence.amount(row.currency, b)).font(NeemaFont.manrope(ChatType.text, .bold)).foregroundColor(SunriseInk.ink(dark))
                        }
                    }
                }
                HStack(spacing: 6) {
                    Text("Hub status").font(NeemaFont.manrope(ChatType.text, .semibold)).foregroundColor(SunriseInk.mutedInk(dark))
                    if paid {
                        StateChip(icon: "checkmark.seal", text: InboxEvidence.hubStatus(row), fg: SunriseInk.teal(dark), bg: SunriseInk.teal(dark).opacity(0.1))
                    } else if closed {
                        StateChip(icon: "clock", text: InboxEvidence.hubStatus(row), fg: SunriseInk.mutedInk(dark), bg: SunriseInk.subtle(dark))
                    } else {
                        StateChip(icon: ref != nil ? "clock" : "link", text: InboxEvidence.hubStatus(row), fg: SunriseInk.amber(dark), bg: SunriseInk.peach(dark))
                    }
                    if let f = row.fulfillment, !f.isEmpty, !closed {
                        StateChip(icon: "shippingbox", text: f, fg: dark ? Color(hex: 0xBBD5FF) : Color(hex: 0x3059A1), bg: dark ? Color(hex: 0x20375A) : Color(hex: 0xECF2FF))
                    }
                }
                FlowLayout(spacing: 10, lineSpacing: 4) {
                    RowAction(icon: "bubble.left.and.bubble.right", text: "Open chat") { onOpen(row.conversationId, false) }
                    if !paid && !closed {
                        RowAction(icon: "wallet.pass", text: "Review payment") { sheet = .review }
                    }
                    RowAction(icon: "clock.arrow.circlepath", text: "Payment history") { sheet = .history }
                }
                if let reports = row.reports, !reports.isEmpty {
                    DisclosureLine(text: "Customer " + (reports.count == 1 ? "report" : "reports (\(reports.count))"), open: reportsOpen) { reportsOpen.toggle() }
                    if reportsOpen {
                        ForEach(reports, id: \.self) { report in
                            VStack(alignment: .leading, spacing: 2) {
                                Text(deskStamp(report.at)).font(NeemaFont.manrope(ChatType.text)).foregroundColor(SunriseInk.mutedInk(dark))
                                if let q = report.quote { Text(q).font(NeemaFont.manrope(ChatType.text)).foregroundColor(SunriseInk.ink(dark)) }
                                RowAction(icon: "bubble.left", text: "Open report chat") { onOpen(report.conversationId, false) }
                            }
                            .padding(.leading, 12)
                            .overlay(Rectangle().fill(SunriseInk.line(dark)).frame(width: 2), alignment: .leading)
                        }
                    }
                }
            }
            .padding(.top, 15).padding(.bottom, 10).padding(.horizontal, 2)
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel(name + (ref.map { " · " + $0 } ?? ""))
        .sheet(item: $sheet) { initial in
            PaymentQueueReview(row: row, initial: initial, close: { sheet = nil }, link: linkReport) { id in
                sheet = nil
                onOpen(id, false)
            }
        }
    }

    private func line<Content: View>(_ icon: String, @ViewBuilder _ content: () -> Content) -> some View {
        HStack(alignment: .top, spacing: 9) {
            Image(systemName: icon).font(.system(size: 11)).foregroundColor(SunriseInk.teal(c.isDark)).frame(width: 16).padding(.top, 2)
            VStack(alignment: .leading, spacing: 2) { content() }
            Spacer(minLength: 0)
        }
    }
}

/// The inbox's Pending / Paid slot (`\.paymentDesk`): the tab counts, the "Payment
/// reported" chats and this desk as the queue's content. Nil for a viewer without
/// conversation AND order access, so those queues stay hidden. While the inbox is
/// on screen it keeps the evidence fresh (180 s; 30 s with the desk open), as
/// `usePayments` does under the web's inbox.
struct PaymentDeskProvider<Content: View>: View {
    @ObservedObject var payments: PaymentsModel
    let channel: String
    let onOpen: (_ conversationId: String, _ profile: Bool) -> Void
    @ViewBuilder let content: () -> Content

    var body: some View {
        let pay = payments.state
        let channel = self.channel
        let onOpen = self.onOpen
        let desk: PaymentDesk? = pay.allowed
            ? PaymentDesk(pending: pay.pendingCount, paid: pay.paidCount, paidMore: pay.more,
                          claims: Set(pay.pending.map(\.conversationId)),
                          content: { paid in AnyView(PaymentReviewDesk(paid: paid, onOpen: onOpen, channel: channel)) })
            : nil
        content()
            .environment(\.paymentDesk, desk)
            .watchingPayments(payments)
    }
}

private enum PaymentQueueSheet: String, Identifiable {
    case review, history
    var id: String { rawValue }
}

private struct PaymentQueueReview: View {
    let row: PaymentEvidence
    let initial: PaymentQueueSheet
    let close: () -> Void
    let link: (String, Int64, Int64?) async throws -> Void
    let open: (String) -> Void
    @EnvironmentObject private var app: AppModel
    @State private var mismatch = false
    @State private var selected: OrderSuggestion?
    @State private var busy = false
    @State private var failed = false

    var body: some View {
        let title = initial == .history ? "Payment history" : mismatch ? "Reference mismatch" : "Review payment"
        let subtitle = [row.name ?? "Customer", row.order ?? row.reference].compactMap { $0 }.joined(separator: " · ")
        let options = (row.suggestions ?? []).filter { (1...HubId.maxSafeInteger).contains($0.id) && !$0.number.isEmpty }
        let mayLink = initial == .review && app.can(Perms.MANAGE_ORDERS) && !options.isEmpty
        InboxQueueSheet(title: title, subtitle: subtitle) {
            Text(InboxEvidence.hubStatus(row)).bold()
            if let amount = row.confirmedAmount { Text(InboxEvidence.amount(row.currency, amount) + " confirmed in Hub") }
            if let confirmed = row.confirmedAt { Text(deskStamp(confirmed)) }
            if mismatch {
                Text("Leave the report Pending while you check the reference with the customer or review the suggested orders.")
            } else {
                let reports = row.reports.flatMap { $0.isEmpty ? nil : $0 } ?? (row.quote.map {
                    [PaymentReport(claimId: row.claimId ?? "", conversationId: row.conversationId, at: row.at, quote: $0)]
                } ?? [])
                ForEach(reports, id: \.self) { report in
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Payment reported by customer").bold()
                        Text(deskStamp(report.at))
                        if let quote = report.quote { Text(quote) }
                        Button("Open report chat") { open(report.conversationId) }.disabled(busy)
                    }
                }
            }
            if mayLink, let claim = row.claimId, !claim.isEmpty {
                ForEach(options, id: \.id) { option in
                    Button {
                        selected = option
                        failed = false
                    } label: {
                        Label(option.number, systemImage: selected == option ? "largecircle.fill.circle" : "circle")
                    }
                    .disabled(busy)
                }
                Button("Link order") {
                    guard let selected, !busy, app.can(Perms.MANAGE_ORDERS) else { return }
                    failed = false
                    busy = true
                    Task {
                        defer { busy = false }
                        do {
                            try await link(claim, selected.id, row.linkedByStaff ? row.hubId : nil)
                            close()
                        } catch { failed = true }
                    }
                }
                .buttonStyle(.borderedProminent)
                .disabled(busy || selected == nil)
            }
            if failed { Text("Couldn’t confirm the order link. Close and refresh the report before retrying.") }
            if initial == .review && !mismatch { Button("Reference mismatch") { mismatch = true }.disabled(busy) }
            Button("Open chat") { open(row.conversationId) }.disabled(busy)
            Button("Done", action: close).disabled(busy)
        }
        .interactiveDismissDisabled(busy)
    }
}
