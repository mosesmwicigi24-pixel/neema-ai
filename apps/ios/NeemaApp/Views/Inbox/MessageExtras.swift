import SwiftUI
import NeemaCore

// What the thread draws for a message that is more than words (Android's
// MessageExtras.kt): a non-plain kind (components/ui/MessageKindCard.tsx), a
// WhatsApp template summary (views/TemplateBubble.tsx), an outreach tag, and a
// Facebook comment's private Messenger reply (views/PrivateCommentReply.tsx).
// The words come from NeemaCore's MessageKinds / ThreadFacts; these only draw.

private struct ExtraTone { let ink: Color; let soft: Color; let border: Color }

private func toneLook(_ t: KindTone) -> ExtraTone {
    switch t {
    case .neutral: return ExtraTone(ink: Color(hex: 0x1C2917), soft: Color(hex: 0xF5F7F2), border: Color(hex: 0xE2E8E0))
    case .info: return ExtraTone(ink: Color(hex: 0x1C2917), soft: Color(hex: 0xF2F7EE), border: Color(hex: 0xD7ECD9))
    case .good: return ExtraTone(ink: Color(hex: 0x128C4B), soft: Color(hex: 0xE7F6EC), border: Color(hex: 0xB7E4C7))
    case .warn: return ExtraTone(ink: Color(hex: 0xA15C00), soft: Color(hex: 0xFFF6E5), border: Color(hex: 0xF3D9A4))
    case .muted: return ExtraTone(ink: Color(hex: 0x57534E), soft: Color(hex: 0xF5F5F4), border: Color(hex: 0xE7E5E4))
    }
}

/// Inside the bubble: icon + title, lines, an optional link, Meta's small print.
struct MessageKindCard: View {
    let view: KindView
    let inbound: Bool
    let fg: Color
    @Environment(\.neema) private var c
    @Environment(\.openURL) private var openURL

    var body: some View {
        let t = toneLook(view.tone)
        let titleInk: Color = !inbound ? fg : ink(t.ink, dark: c.isDark)
        let lineInk: Color = !inbound ? fg.opacity(0.85) : (c.isDark ? c.textMid : Color(hex: 0x57534E))
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .top, spacing: 8) {
                Text(view.icon).font(.system(size: 14)).accessibilityHidden(true)
                Text(view.title).font(NeemaFont.manrope(ChatType.text, .semibold)).foregroundColor(titleInk).fixedSize(horizontal: false, vertical: true)
            }
            ForEach(Array(view.lines.enumerated()), id: \.offset) { _, l in
                Text(l).font(NeemaFont.manrope(ChatType.text)).lineSpacing(3).foregroundColor(lineInk).padding(.leading, 28)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let link = view.link, let u = URL(string: link.href) {
                Button { openURL(u) } label: {
                    HStack(spacing: 4) {
                        Text(link.label).font(NeemaFont.manrope(ChatType.text, .semibold))
                        Text("↗").font(NeemaFont.manrope(ChatType.text))
                    }
                    .foregroundColor(Color(hex: 0x128C4B))
                    .padding(.horizontal, 12).frame(height: 32)
                    .background(Capsule().fill(Color.white))
                    .overlay(Capsule().stroke(Color(hex: 0xB7E4C7)))
                }
                .padding(.leading, 28)
            }
            if let d = view.details {
                Text(d).font(NeemaFont.manrope(ChatType.text)).foregroundColor(c.isDark ? c.muted : Color(hex: 0x78716C)).padding(.leading, 28)
            }
        }
        .frame(minWidth: 180, maxWidth: 320, alignment: .leading)
    }
}

/// A centred event line (a number change, a call-permission tap, a photo album notice).
struct MessageKindPill: View {
    let view: KindView
    let at: String?
    @Environment(\.neema) private var c

    var body: some View {
        let t = toneLook(view.tone)
        let look = tintOf(t.soft, t.ink, t.border, dark: c.isDark)
        let rule = c.isDark ? c.border : Color(hex: 0xE7E5E4)
        let sub = c.isDark ? c.muted : Color(hex: 0x57534E)
        HStack(spacing: 0) {
            Rectangle().fill(rule).frame(height: 1)
            FlowLayout(spacing: 6, lineSpacing: 2) {
                Text(view.icon).font(.system(size: 10)).accessibilityHidden(true)
                Text(view.title).font(NeemaFont.manrope(ChatType.text, .semibold)).foregroundColor(look.fg)
                ForEach(Array(view.lines.enumerated()), id: \.offset) { _, l in
                    Text("· \(l)").font(NeemaFont.manrope(ChatType.text)).foregroundColor(sub)
                }
                if let ms = Fmt.millis(at) {
                    Text("· \(Self.clock.string(from: Date(timeIntervalSince1970: Double(ms) / 1000)))").font(NeemaFont.manrope(ChatType.text)).foregroundColor(sub)
                }
            }
            .padding(.horizontal, 12).padding(.vertical, 4)
            .background(Capsule().fill(look.bg))
            .overlay(Capsule().stroke(look.border))
            .fixedSize(horizontal: false, vertical: true)
            .padding(.horizontal, 8)
            .layoutPriority(1)
            Rectangle().fill(rule).frame(height: 1)
        }
        .padding(.vertical, 8)
        .accessibilityElement(children: .combine)
    }

    private static let clock: DateFormatter = { let f = DateFormatter(); f.dateFormat = "HH:mm"; return f }()
}

/// The delivery tag colour under an outbound text: amber/slate on Neema's dark bubble, ink on ours.
func badgeInk(ai: Bool, warn: Bool) -> Color {
    ai ? (warn ? Color(hex: 0xFCD34D) : Color(hex: 0xCBD5E1)) : Color(hex: 0x0A2E05)
}

/// "follow-up · read" under an unprompted outbound text.
struct OutreachLine: View {
    let badge: OutreachBadge
    let ai: Bool
    var body: some View {
        Text(badge.label + (badge.detail.map { " · \($0)" } ?? ""))
            .font(NeemaFont.manrope(ChatType.text)).foregroundColor(badgeInk(ai: ai, warn: badge.warn)).padding(.top, 4)
    }
}

/// A WhatsApp template sent from its slots: the order, the update, a receipt link, the saved details.
struct TemplateBubble: View {
    let summary: TemplateSummary
    let badge: OutreachBadge?
    let ai: Bool
    let fg: Color
    @Environment(\.openURL) private var openURL
    @State private var open = false

    var body: some View {
        let lines = MessageKinds.paymentUpdateLines(summary.status)
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Image(systemName: "doc.text").font(.system(size: 12))
                Text("Template summary" + (summary.recipient.map { " · \($0)" } ?? "")).font(NeemaFont.manrope(ChatType.text, .semibold))
                    .accessibilityAddTraits(.isHeader)
            }
            if let o = summary.order { Text(o).font(NeemaFont.manrope(ChatType.text, .medium)).padding(.leading, 23) }
            if let lines = lines, lines.count == 2 {
                VStack(alignment: .leading, spacing: 4) {
                    HStack(alignment: .top, spacing: 8) {
                        Image(systemName: "wallet.pass").font(.system(size: 11)).opacity(0.8).frame(width: 15)
                        Text(lines[0]).font(NeemaFont.manrope(ChatType.text))
                    }
                    HStack(alignment: .top, spacing: 8) {
                        Image(systemName: "shippingbox").font(.system(size: 11)).opacity(0.8).frame(width: 15)
                        Text(lines[1] + ".").font(NeemaFont.manrope(ChatType.text))
                    }
                }
            } else if let st = summary.status {
                Text(st).font(NeemaFont.manrope(ChatType.text)).lineSpacing(3).fixedSize(horizontal: false, vertical: true)
            }
            if let r = summary.receipt, let u = URL(string: r) {
                Button { openURL(u) } label: {
                    HStack(spacing: 8) {
                        Image(systemName: "doc.plaintext").font(.system(size: 12))
                        Text("View receipt").font(NeemaFont.manrope(ChatType.text, .semibold))
                        Spacer(minLength: 0)
                        Image(systemName: "arrow.up.right").font(.system(size: 10))
                    }
                    .foregroundColor(fg)
                    .padding(.horizontal, 10).frame(minHeight: 40)
                    .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(Color.white.opacity(0.1)))
                    .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous).stroke(fg.opacity(0.3)))
                }
            }
            Rectangle().fill(fg.opacity(0.2)).frame(height: 1)
            HStack(alignment: .center, spacing: 8) {
                Button { withAnimation(.easeOut(duration: 0.15)) { open.toggle() } } label: {
                    HStack(spacing: 2) {
                        Text("Saved details").font(NeemaFont.manrope(ChatType.text))
                        Image(systemName: "chevron.down").font(.system(size: 8)).rotationEffect(.degrees(open ? 180 : 0))
                    }
                    .foregroundColor(fg).frame(minHeight: 32)
                }
                .accessibilityLabel(open ? "Hide saved details" : "Show saved details")
                Spacer(minLength: 0)
                if let b = badge {
                    HStack(spacing: 4) {
                        if b.warn { Image(systemName: "exclamationmark.triangle").font(.system(size: 9)) }
                        if !b.label.isEmpty { Text(String(b.label.prefix(1)).uppercased() + String(b.label.dropFirst())).font(NeemaFont.manrope(ChatType.text)) }
                    }
                    .foregroundColor(badgeInk(ai: ai, warn: b.warn))
                }
            }
            if let d = badge?.detail { Text(d).font(NeemaFont.manrope(ChatType.text)).frame(maxWidth: .infinity, alignment: .trailing) }
            if open {
                VStack(alignment: .leading, spacing: 4) {
                    detail("Template", summary.template)
                    detail("First name", summary.name)
                    if let o = summary.fieldOrder { detail("Order", o) }
                }
            }
        }
        .foregroundColor(fg)
        .frame(maxWidth: 360, alignment: .leading)
    }

    private func detail(_ k: String, _ v: String) -> some View {
        HStack(alignment: .top, spacing: 0) {
            Text(k).font(NeemaFont.manrope(ChatType.text)).opacity(0.8).frame(width: 76, alignment: .leading)
            Text(v).font(NeemaFont.manrope(ChatType.text))
        }
    }
}

/// A Facebook comment's private Messenger reply and its staff follow-up links.
struct PrivateCommentReplyCard: View {
    let reply: PrivateReply
    let onOpenThread: (String) -> Void
    @Environment(\.neema) private var c
    @State private var open = false

    var body: some View {
        let bg = c.isDark ? c.bg3 : Color(hex: 0xF8FAFC)
        let border = c.isDark ? c.border : Color(hex: 0xCBD5E1)
        let text = c.isDark ? c.text : Color(hex: 0x0F172A)
        let muted = c.isDark ? c.muted : Color(hex: 0x475569)
        let tint = c.isDark ? Palette.blue200 : Palette.blue700
        let shape = RoundedRectangle(cornerRadius: 12, style: .continuous)
        let thread = reply.status == "accepted" ? reply.messengerConversationId : nil
        let external = reply.status == "accepted" ? (reply.threadUrl ?? reply.pageInboxUrl).flatMap { URL(string: $0) } : nil

        VStack(alignment: .leading, spacing: 6) {
            Button { withAnimation(.easeOut(duration: 0.15)) { open.toggle() } } label: {
                HStack(spacing: 8) {
                    Image(systemName: "bubble.left")
                        .font(.system(size: 13, weight: .medium)).foregroundColor(tint)
                        .frame(width: 28, height: 28)
                        .background(RoundedRectangle(cornerRadius: 8).fill(tint.opacity(0.10)))
                        .accessibilityHidden(true)
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Private Messenger reply").font(NeemaFont.manrope(ChatType.text, .semibold)).foregroundColor(text)
                        Text(reply.statusLabel).font(NeemaFont.manrope(ChatType.text, .medium)).foregroundColor(statusColor(fallback: muted))
                    }
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 0)
                    Image(systemName: "chevron.down").font(.system(size: 10, weight: .semibold))
                        .foregroundColor(muted).rotationEffect(.degrees(open ? 180 : 0))
                        .accessibilityHidden(true)
                }
                .frame(minHeight: 44).contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityHint(open ? "Hide private reply" : "Show private reply")

            if thread != nil || external != nil {
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 2) { actions(thread: thread, external: external, tint: tint) }
                    VStack(alignment: .leading, spacing: 2) { actions(thread: thread, external: external, tint: tint) }
                }
                .buttonStyle(.plain)
            }

            if open {
                Divider()
                Text(reply.text).font(NeemaFont.manrope(ChatType.text)).lineSpacing(3).foregroundColor(text)
                    .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
                if let tr = reply.translation {
                    Divider()
                    VStack(alignment: .leading, spacing: 4) {
                        Text("English translation").font(NeemaFont.manrope(ChatType.text, .medium)).foregroundColor(muted)
                        Text(tr).font(NeemaFont.manrope(ChatType.text)).foregroundColor(text).fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
        }
        .padding(8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(bg, in: shape)
        .overlay(shape.strokeBorder(border))
        .padding(.top, 8)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Private Messenger reply")
    }

    private func statusColor(fallback: Color) -> Color {
        switch reply.status {
        case "accepted": c.isDark ? Palette.emerald200 : Palette.emerald700
        case "failed": c.isDark ? Palette.red200 : Palette.red700
        default: fallback
        }
    }

    @ViewBuilder
    private func actions(thread: String?, external: URL?, tint: Color) -> some View {
        if let thread {
            Button { onOpenThread(thread) } label: {
                actionLabel("Messenger", icon: "arrow.right", tint: tint, primary: true)
            }
            .accessibilityLabel("Open Messenger thread")
        }
        if let external {
            Link(destination: external) {
                actionLabel(reply.threadUrl != nil ? "Meta thread" : "Meta inbox",
                            icon: "arrow.up.right", tint: tint, primary: thread == nil)
            }
            .accessibilityLabel(reply.threadUrl != nil ? "Open in Meta Business Suite" : "Open Page inbox in Meta")
        }
    }

    private func actionLabel(_ title: String, icon: String, tint: Color, primary: Bool) -> some View {
        HStack(spacing: 5) {
            Text(title).font(NeemaFont.manrope(ChatType.text, .semibold))
                .fixedSize(horizontal: false, vertical: true)
            Image(systemName: icon).font(.system(size: 10, weight: .semibold)).accessibilityHidden(true)
        }
        .foregroundColor(tint)
        .padding(.horizontal, 10).padding(.vertical, 4)
        .frame(minHeight: 44)
        .background(primary ? tint.opacity(0.12) : Color.clear, in: RoundedRectangle(cornerRadius: 8))
        .contentShape(Rectangle())
    }
}
