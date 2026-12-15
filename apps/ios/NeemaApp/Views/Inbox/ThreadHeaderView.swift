import SwiftUI
import NeemaCore

// The open conversation's header (web #458 / #434: SunriseInbox.tsx
// ThreadIdentity + SalesSummary, ConversationsView.tsx headerControls;
// Android's ThreadHeader.kt): who the customer is — photo with their country's
// flag, name (tap for the profile), country and lead stage, the channel, their
// number and who is handling it — then Note, the one hand-off control
// (Intercept or Release) and More for everything used less. The lead score and
// verified purchases sit under it for people who may see payments.

/// The web's `--ink` family for the Sunrise header, light and dark.
private struct HeadInk {
    let ink, muted, line, paper, subtle, teal, amber, peach: Color
    static func of(_ dark: Bool) -> HeadInk {
        dark ? HeadInk(ink: Color(hex: 0xF3FAF6), muted: Color(hex: 0xB2C7C2), line: Color(hex: 0x314359), paper: Color(hex: 0x101B30),
                       subtle: Color(hex: 0x1D2C41), teal: Color(hex: 0x57E8BC), amber: Color(hex: 0xFFBF60), peach: Color(hex: 0x432F1D))
            : HeadInk(ink: Color(hex: 0x18332B), muted: Color(hex: 0x536B63), line: Color(hex: 0xE4EBE6), paper: .white,
                      subtle: Color(hex: 0xF3F6F4), teal: Color(hex: 0x007761), amber: Color(hex: 0x9E4C00), peach: Color(hex: 0xFFF0D6))
    }
}

/// The three header buttons (Note / Intercept / Release), each in its own colour.
enum HeaderTone { case note, intercept, release }

struct HeaderControl: Identifiable {
    let label: String
    let tone: HeaderTone
    let busyKey: String?
    let action: () -> Void
    var id: String { label }
}

/// One line of the More menu. `changesState` lines wait while a control is in flight.
struct HeaderMenuItem: Identifiable {
    let label: String
    var systemImage: String? = nil
    var changesState = false
    var danger = false
    let action: () -> Void
    var id: String { label }
}

/// The glance under the header: idle (nothing yet), failed (tap to retry) or read.
enum GlanceState: Equatable {
    case idle
    case failed
    case ready(CustomerGlance)
}

struct ThreadHeader: View {
    let conv: Conversation
    let siblings: [Conversation]
    let me: String?
    let convBusy: String
    let wide: Bool
    let controls: [HeaderControl]
    let menu: [HeaderMenuItem]
    let locked: Bool
    let showBack: Bool
    let onBack: () -> Void
    let canCall: Bool
    let onCall: () -> Void
    let onProfile: (() -> Void)?
    let onSwitch: (Conversation) -> Void
    var glance: GlanceState = .idle
    var onRetryGlance: () -> Void = {}
    @Environment(\.neema) private var c

    var body: some View {
        let h = HeadInk.of(c.isDark)
        // A phone: the identity takes the whole first line and the controls sit
        // under it on the right, beside the lead score.
        content(h, narrow: !wide)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(LinearGradient(colors: c.isDark ? [Color(hex: 0x19283A), Color(hex: 0x122C2D)] : [Color(hex: 0xFFFDF9), Color(hex: 0xF5FAF7)],
                                   startPoint: .leading, endPoint: .trailing))
    }

    @ViewBuilder
    private func content(_ h: HeadInk, narrow: Bool) -> some View {
        let ready: CustomerGlance? = { if case .ready(let g) = glance { return g }; return nil }()
        let money = ready.map(ThreadFacts.money) ?? []
        let orders = money.reduce(0) { $0 + $1.orders }
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 0) {
                if showBack {
                    Button(action: onBack) { Image(systemName: "chevron.left").font(.system(size: 16, weight: .semibold)).foregroundColor(h.ink).frame(width: 36, height: 44) }
                        .accessibilityLabel("Back to inbox")
                }
                ThreadIdentityView(c: conv, siblings: siblings, me: me, locked: locked, wide: wide, onProfile: onProfile, onSwitch: onSwitch, h: h)
                    .frame(maxWidth: .infinity, alignment: .leading)
                if !narrow { HeaderControlsView(controls: controls, menu: menu, convBusy: convBusy, canCall: canCall, onCall: onCall, h: h).padding(.leading, 8) }
            }
            if narrow {
                HStack(spacing: 0) {
                    if let s = ready?.leadScore { LeadScoreView(score: s, h: h) }
                    Spacer(minLength: 0)
                    HeaderControlsView(controls: controls, menu: menu, convBusy: convBusy, canCall: canCall, onCall: onCall, h: h)
                }
                .padding(.top, 2)
            } else if let s = ready?.leadScore {
                LeadScoreView(score: s, h: h).padding(.top, 6)
            }
            if glance == .failed {
                Button(action: onRetryGlance) {
                    Text("Customer summary unavailable · Retry").font(NeemaFont.manrope(ChatType.text, .semibold)).foregroundColor(h.muted)
                        .padding(.horizontal, 6).frame(minHeight: 32)
                }
                .padding(.top, 6)
            }
            if orders > 0 || !money.isEmpty { SalesStatsView(orders: orders, money: money, h: h) }
        }
        .padding(.horizontal, narrow ? 8 : 16).padding(.vertical, narrow ? 8 : 10)
    }
}

private struct ThreadIdentityView: View {
    let c: Conversation
    let siblings: [Conversation]
    let me: String?
    let locked: Bool
    let wide: Bool
    let onProfile: (() -> Void)?
    let onSwitch: (Conversation) -> Void
    let h: HeadInk

    var body: some View {
        let number = ThreadFacts.chatNumber(channel: c.channel, waId: c.waId)
        let phone = number.isEmpty ? "" : Fmt.formatPhone(number)
        let name = Inbox.isWebVisitor(c.waId) && (c.name ?? "").trimmingCharacters(in: .whitespaces).isEmpty
            ? "Website visitor" : Fmt.displayName(c.name, phone.isEmpty ? nil : phone)
        let duplicate = ThreadFacts.phoneIsName(name, phone: phone)
        let st = channelStyle(c.channel)
        HStack(alignment: .center, spacing: wide ? 12 : 10) {
            AvatarView(name: name, url: c.avatarUrl, size: 44)
                .overlay(alignment: .topTrailing) {
                    if let flag = ThreadFacts.flag(c.countryIso) {
                        Text(flag).font(.system(size: 11))
                            .frame(width: 22, height: 22)
                            .background(Circle().fill(h.paper))
                            .overlay(Circle().stroke(h.paper, lineWidth: 2))
                            .offset(x: 3, y: -3)
                            .accessibilityLabel(ThreadFacts.country(iso: c.countryIso, fallback: nil) ?? "")
                    }
                }
            VStack(alignment: .leading, spacing: 2) {
                FlowLayout(spacing: 8, lineSpacing: 2) {
                    if let p = onProfile {
                        Button(action: p) { Text(name).font(NeemaFont.manrope(ChatType.name, .semibold)).foregroundColor(h.ink).lineLimit(2).multilineTextAlignment(.leading) }
                            .buttonStyle(.plain)
                            .accessibilityHint("View customer profile")
                    } else {
                        Text(name).font(NeemaFont.manrope(ChatType.name, .semibold)).foregroundColor(h.ink).lineLimit(2)
                    }
                    if let country = ThreadFacts.country(iso: c.countryIso, fallback: c.country) {
                        Text(country).font(NeemaFont.manrope(ChatType.text, .medium)).foregroundColor(h.muted)
                    }
                    StageChipView(stage: ThreadFacts.stage(c), h: h)
                }
                FlowLayout(spacing: 8, lineSpacing: 2) {
                    ChannelCodeChip(channel: c.channel).accessibilityLabel(st.label)
                    if !phone.isEmpty && !duplicate {
                        Text(phone).font(NeemaFont.manrope(ChatType.text, .medium)).monospacedDigit().foregroundColor(h.ink).lineLimit(1)
                    } else if Inbox.isWebVisitor(c.waId) {
                        Text("Web chat").font(NeemaFont.manrope(ChatType.text)).foregroundColor(h.muted)
                    }
                    HandlerChipView(c: c, me: me, locked: locked, full: wide, h: h)
                    // The same person on other channels: one tap switches the thread.
                    if siblings.count > 1 {
                        ForEach(siblings) { s in
                            let open = s.id == c.id
                            ChannelCodeChip(channel: s.channel, open: open)
                                .contentShape(Rectangle())
                                .onTapGesture { if !open { onSwitch(s) } }
                                .accessibilityLabel("Open the \(channelStyle(s.channel).label) thread")
                        }
                    }
                }
            }
        }
    }
}

/// "● Qualified" — the CRM's lead stage, its dot in the pipeline's colour.
private struct StageChipView: View {
    let stage: String
    let h: HeadInk
    var body: some View {
        let key = stage.lowercased()
        let color = key == "qualified" || key == "won" ? h.teal : h.muted
        let dot: Color = {
            switch key {
            case "contacted": return Color(hex: 0x409BF2)
            case "proposal", "negotiation": return Color(hex: 0x9270F6)
            case "lost": return Color(hex: 0xEF5757)
            default: return color
            }
        }()
        HStack(spacing: 4) {
            Circle().fill(dot).frame(width: 6, height: 6)
            Text(ThreadFacts.stageLabel(stage)).font(NeemaFont.manrope(ChatType.text, .medium)).foregroundColor(color).lineLimit(1)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Lead stage: \(stage)")
    }
}

/// Who answers: "Handled by you" (amber on peach), a colleague, Neema, Unassigned, Paused — or a lock.
private struct HandlerChipView: View {
    let c: Conversation
    let me: String?
    let locked: Bool
    let full: Bool
    let h: HeadInk
    var body: some View {
        let hd = ThreadFacts.handling(c, agent: me)
        let label = full && hd.assigned ? "Handled by " + (hd.mine ? "you" : hd.label) : hd.label
        let tint = hd.mine ? h.amber : h.muted
        HStack(spacing: 4) {
            if locked { Image(systemName: "lock.fill").font(.system(size: 9)).foregroundColor(tint) }
            else if c.interceptMode == "ai" { Image(systemName: "sparkles").font(.system(size: 9)).foregroundColor(h.teal) }
            else { Image(systemName: "person.fill").font(.system(size: 9)).foregroundColor(tint) }
            Text(label).font(NeemaFont.manrope(ChatType.text, hd.mine ? .bold : .semibold)).foregroundColor(tint).lineLimit(1)
        }
        .padding(.horizontal, hd.mine ? 7 : 0).padding(.vertical, hd.mine ? 2 : 0)
        .background(Group { if hd.mine { RoundedRectangle(cornerRadius: 7, style: .continuous).fill(h.peach) } })
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(locked ? "Locked — \(label). This colleague must release or transfer the chat first" : label)
    }
}

private struct HeaderControlsView: View {
    let controls: [HeaderControl]
    let menu: [HeaderMenuItem]
    let convBusy: String
    let canCall: Bool
    let onCall: () -> Void
    let h: HeadInk
    @Environment(\.neema) private var c

    var body: some View {
        HStack(spacing: 4) {
            ForEach(controls) { a in
                let look = colors(a.tone)
                // Exactly-once: while one control is in flight every control that changes state waits.
                let enabled = a.busyKey == nil || convBusy.isEmpty
                let busy = a.busyKey != nil && convBusy == a.busyKey
                Button(action: a.action) {
                    HStack(spacing: 4) {
                        if busy { ProgressView().scaleEffect(0.6).tint(look.fg) }
                        else {
                            switch a.tone {
                            case .note: Image(systemName: "note.text").font(.system(size: 10))
                            case .intercept: Image(systemName: "hand.raised.fill").font(.system(size: 10))
                            case .release: Text("↩").font(NeemaFont.manrope(ChatType.text))
                            }
                        }
                        Text(a.label).font(NeemaFont.manrope(ChatType.text, .bold)).lineLimit(1)
                    }
                    .foregroundColor(look.fg)
                    .padding(.horizontal, 8).frame(height: 32)
                    .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(look.bg))
                    .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous).stroke(look.bd))
                    .frame(minHeight: 44)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .disabled(!enabled || busy)
                .opacity(enabled ? 1 : 0.4)
            }
            if canCall {
                Button(action: onCall) { Image(systemName: "phone.fill").font(.system(size: 15)).foregroundColor(ChannelColors.whatsApp).frame(width: 44, height: 44) }
                    .accessibilityLabel("Call on WhatsApp")
            }
            if !menu.isEmpty {
                Menu {
                    ForEach(menu) { item in
                        if item.danger { Divider() }
                        Button(role: item.danger ? .destructive : nil, action: item.action) {
                            if let img = item.systemImage { Label(item.label, systemImage: img) } else { Text(item.label) }
                        }
                        .disabled(item.changesState && !convBusy.isEmpty)
                    }
                } label: {
                    Image(systemName: "ellipsis").font(.system(size: 13, weight: .semibold)).foregroundColor(h.ink)
                        .frame(width: 32, height: 32)
                        .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(h.paper))
                        .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous).stroke(h.line))
                        .frame(width: 44, height: 44)
                }
                .accessibilityLabel("More actions")
            }
        }
    }

    private func colors(_ t: HeaderTone) -> (bg: Color, bd: Color, fg: Color) {
        switch t {
        case .note: return c.isDark ? (Color(hex: 0x193D39), Color(hex: 0x28534B), Color(hex: 0xA6EEE0)) : (Color(hex: 0xE8F3F1), Color(hex: 0xD0E7E2), Color(hex: 0x17685D))
        case .intercept: return c.isDark ? (Color(hex: 0xFFAD27), Color(hex: 0xFFAD27), Color(hex: 0x2F1B00)) : (Color(hex: 0xFF9B0A), Color(hex: 0xE99008), Color(hex: 0x352100))
        case .release: return c.isDark ? (Color(hex: 0x352846), Color(hex: 0x543A6B), Color(hex: 0xE1C5FF)) : (Color(hex: 0xF3EBFF), Color(hex: 0xE5D7FA), Color(hex: 0x7140A4))
        }
    }
}

private struct LeadScoreView: View {
    let score: Int
    let h: HeadInk
    var body: some View {
        HStack(spacing: 0) {
            Text("Lead score ").font(NeemaFont.manrope(ChatType.text)).foregroundColor(h.muted)
            Text("\(score)/100").font(NeemaFont.manrope(ChatType.text, .bold)).foregroundColor(h.ink)
        }
        .padding(.horizontal, 8).padding(.vertical, 4)
        .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(h.teal.opacity(0.07)))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Lead score \(score) out of 100")
    }
}

/// "Past purchases 3 | Collected KES 12,000": verified Hub money only (crm.py _glance).
private struct SalesStatsView: View {
    let orders: Int
    let money: [CustomerGlance.Collected]
    let h: HeadInk
    var body: some View {
        var cells: [(String, String)] = []
        if orders > 0 { cells.append(("Past purchases", "\(orders)")) }
        for m in money { cells.append(("Collected", "\(m.currency) \(ThreadFacts.amount(m.amount))")) }
        return VStack(spacing: 8) {
            Rectangle().fill(h.line).frame(height: 1)
            HStack(spacing: 0) {
                ForEach(Array(cells.enumerated()), id: \.offset) { i, cell in
                    if i > 0 { Rectangle().fill(h.line).frame(width: 1) }
                    VStack(spacing: 2) {
                        Text(cell.0).font(NeemaFont.manrope(ChatType.text)).foregroundColor(h.muted).lineLimit(1)
                        Text(cell.1).font(NeemaFont.manrope(ChatType.text, .bold)).foregroundColor(h.ink).lineLimit(1)
                    }
                    .frame(maxWidth: .infinity).padding(.horizontal, 6)
                }
            }
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityElement(children: .combine)
            .accessibilityLabel("Sales summary")
        }
        .padding(.top, 8)
    }
}
