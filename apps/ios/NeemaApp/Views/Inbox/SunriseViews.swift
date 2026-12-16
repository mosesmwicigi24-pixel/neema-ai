import SwiftUI
import NeemaCore

/// The Pending / Paid payment desk (SunriseInbox.tsx PaymentList), supplied by the
/// payment-review screen through the environment (Android `LocalPaymentDesk`): the
/// counts its queue tabs show, and what opens in place of the chat list. Without
/// one, those two queues are not offered.
struct PaymentDesk {
    /// People with a pending report; nil while unknown (loading, partial, failed).
    var pending: Int?
    /// People with a confirmed payment; nil while unknown.
    var paid: Int?
    /// Older Hub orders not yet checked: the Paid count reads "N+".
    var paidMore: Bool = false
    /// Conversations whose customer reported a payment ("Payment reported" on the row).
    var claims: Set<String> = []
    var content: (_ paid: Bool) -> AnyView
}

private struct PaymentDeskKey: EnvironmentKey { static let defaultValue: PaymentDesk? = nil }

extension EnvironmentValues {
    var paymentDesk: PaymentDesk? {
        get { self[PaymentDeskKey.self] }
        set { self[PaymentDeskKey.self] = newValue }
    }
}

/// Channel tabs (Email + SMS hidden for now — no traffic yet, as on the web).
let SUNRISE_CHANNELS: [(id: String, label: String, short: String)] = [
    ("all", "All channels", "All"), ("whatsapp", "WhatsApp Business", "WA"), ("facebook", "Facebook", "FB"),
    ("messenger", "Messenger", "MSG"), ("instagram", "Instagram", "IG"),
]

private func queueSymbol(_ key: String) -> String {
    switch key {
    case "yours": return "person.crop.circle"
    case "returning": return "person.crop.circle.badge.checkmark"
    case "attention": return "hand.raised"
    case "pending": return "wallet.pass"
    case "paid": return "checkmark.seal"
    default: return "bubble.left.and.bubble.right"
    }
}

/// The counts a queue tab shows: the server's for the chat queues, the desk's for Pending / Paid.
func sunriseQueueCount(_ key: String, _ summary: InboxSummary?, _ desk: PaymentDesk?) -> String {
    switch key {
    case "pending": return Sunrise.countLabel(desk?.pending)
    case "paid": return Sunrise.countLabel(desk?.paid, more: desk?.paidMore == true)
    default: return Sunrise.countLabel(Sunrise.countOf(key, summary))
    }
}

/// "N live": human-held conversations across all channels.
struct SunriseLivePill: View {
    let n: Int
    let s: SunriseColors
    let phone: Bool
    var body: some View {
        let fg = phone ? s.positiveInk : s.teal
        HStack(spacing: phone ? 5 : 6) {
            Circle().fill(phone ? s.positiveIndicator : fg).frame(width: 6, height: 6)
            Text("\(n) live").font(NeemaFont.manrope(ChatType.text, .semibold)).foregroundColor(fg).lineLimit(1).fixedSize()
        }
        .padding(.horizontal, 8).padding(.vertical, phone ? 5 : 3)
        .background(Capsule().fill(phone ? s.positiveSurface : s.paper))
        .overlay(Capsule().stroke(phone ? Color.clear : s.line))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(n) live — human-held conversations across all channels")
    }
}

/// The iPad's Sunrise masthead: the warm gradient with the plant banner, "Inbox"
/// (or "Payment review") and the live count.
struct SunriseMast<Content: View>: View {
    let title: String
    let live: Int?
    let s: SunriseColors
    @ViewBuilder let content: () -> Content

    var body: some View {
        VStack(spacing: 0) {
            ZStack(alignment: .leading) {
                Image("NeemaInboxPlant").resizable().scaledToFit().frame(width: 90, height: 78).opacity(0.3)
                    .frame(maxWidth: .infinity, alignment: .trailing).padding(.trailing, 10)
                    .accessibilityHidden(true)
                HStack(spacing: 13) {
                    Text(title).font(NeemaFont.manrope(ChatType.name, .bold)).tracking(-0.6).foregroundColor(s.ink)
                        .accessibilityAddTraits(.isHeader)
                    if let n = live { SunriseLivePill(n: n, s: s, phone: false) }
                }
                .padding(.horizontal, 6).padding(.vertical, 10)
            }
            .frame(minHeight: 88)
            content()
        }
        .padding(.horizontal, 13).padding(.bottom, 10)
        .background(
            s.dark
                ? LinearGradient(colors: [Color(hex: 0x1B2638), Color(hex: 0x3C302F)], startPoint: .topLeading, endPoint: .bottomTrailing)
                : LinearGradient(stops: [.init(color: Color(hex: 0xFFFBF7), location: 0), .init(color: Color(hex: 0xFBF1E8), location: 0.65),
                                         .init(color: Color(hex: 0xF4E4D5), location: 1)], startPoint: .topLeading, endPoint: .bottomTrailing)
        )
    }
}

/// Work queues: icon and count over a short label, each in its own colour.
struct SunriseQueueTabs: View {
    let queues: [SunriseQueue]
    let active: String
    let counts: (String) -> String
    let s: SunriseColors
    let onChoose: (String) -> Void

    var body: some View {
        let phone = s.phone
        HStack(spacing: phone ? 4 : 2) {
            ForEach(queues, id: \.key) { q in
                let on = q.key == active
                let color = SunriseTheme.queueColor(q.key, s)
                let chats = q.key == "all"
                let count = counts(q.key)
                let labelInk: Color = on && chats ? (phone ? SunriseTheme.chatsAmberInk : .white) : color
                let countInk: Color = on && chats ? (phone ? SunriseTheme.chatsAmberInk : .white) : s.ink
                Button { onChoose(q.key) } label: {
                    VStack(spacing: phone ? 3 : 1) {
                        HStack(spacing: phone ? 4 : 3) {
                            if phone {
                                Image(systemName: queueSymbol(q.key)).font(.system(size: 10, weight: .medium))
                                    .foregroundColor(on && chats ? SunriseTheme.chatsAmberInk : color).frame(width: 15, height: 15)
                            } else {
                                Image(systemName: queueSymbol(q.key)).font(.system(size: 10, weight: .medium))
                                    .foregroundColor(on && chats ? Color(hex: 0xE9FFF5) : color)
                                    .frame(width: 20, height: 20)
                                    .background(RoundedRectangle(cornerRadius: 6, style: .continuous).fill(
                                        on && chats ? Color.white.opacity(0.1) : s.mix(color, 0.11)))
                            }
                            Text(count).font(NeemaFont.manrope(ChatType.text, phone ? .extrabold : .bold)).foregroundColor(countInk).lineLimit(1).fixedSize()
                        }
                        Text(q.short).font(NeemaFont.manrope(ChatType.text, on ? .bold : .medium)).foregroundColor(labelInk).lineLimit(1).fixedSize()
                    }
                    .frame(maxWidth: .infinity, minHeight: phone ? 48 : 44)
                    .background(fill(on: on, chats: chats, color: color))
                    .overlay(alignment: .bottom) {
                        if on && !phone {
                            UnevenRoundedRectangle(topLeadingRadius: 3, topTrailingRadius: 3)
                                .fill(chats ? Color(hex: 0xFAB32E) : color)
                                .frame(width: 14, height: 2)
                                .padding(.bottom, 3)
                        }
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(q.label + (count == "–" ? ", count unavailable" : ", \(count)"))
                .accessibilityHint(q.hint)
                .accessibilityAddTraits(on ? .isSelected : [])
            }
        }
        .padding(phone ? 4 : 3)
        .background(RoundedRectangle(cornerRadius: phone ? 15 : 14, style: .continuous).fill(s.paper))
        .overlay(RoundedRectangle(cornerRadius: phone ? 15 : 14, style: .continuous).stroke(phone ? s.outline : s.line))
    }

    @ViewBuilder private func fill(on: Bool, chats: Bool, color: Color) -> some View {
        if !on {
            Color.clear
        } else if chats && s.phone {
            RoundedRectangle(cornerRadius: 11, style: .continuous).fill(SunriseTheme.chatsAmber)
        } else if chats {
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(LinearGradient(colors: [Color(hex: 0x196150), Color(hex: 0x134535)], startPoint: .topLeading, endPoint: .bottomTrailing))
                .padding(.vertical, 3).padding(.horizontal, 2)
        } else if s.phone {
            RoundedRectangle(cornerRadius: 11, style: .continuous).fill(s.mix(color, 0.13))
        } else {
            RoundedRectangle(cornerRadius: 8, style: .continuous).fill(s.mix(color, 0.13)).padding(.vertical, 3).padding(.horizontal, 2)
        }
    }
}

/// The phone's Figma channel marks (the PNGs in public/inbox); "All" is the amber grid tile.
struct SunriseChannelMark: View {
    let id: String
    let size: CGFloat
    var body: some View {
        switch id {
        case "whatsapp": Image("InboxWhatsApp").resizable().scaledToFit().frame(width: size, height: size)
        case "facebook": Image("InboxFacebook").resizable().scaledToFit().frame(width: size, height: size)
        case "messenger": Image("InboxMessenger").resizable().scaledToFit().frame(width: size, height: size)
        case "instagram": Image("InboxInstagram").resizable().scaledToFit().frame(width: size, height: size)
        default: SunriseChannelGlyph(channel: id, size: size, tile: true)
        }
    }
}

/// SunriseInbox.tsx ChannelIcon: the network's glyph in white on its brand gradient.
struct SunriseChannelGlyph: View {
    let channel: String
    let size: CGFloat
    var tile: Bool = false
    var ring: Color? = nil

    var body: some View {
        let square = channel == "all" || channel == "instagram"
        let radius: CGFloat = square ? (tile ? size * 0.3 : 6) : size / 2
        ZStack {
            RoundedRectangle(cornerRadius: radius, style: .continuous).fill(fill)
            if channel == "all" {
                Image(systemName: "square.grid.2x2").font(.system(size: size * 0.42, weight: .semibold)).foregroundColor(Color(hex: 0x302400))
            } else if let d = ChannelIcons.of(channel) {
                SVGIcon(d: d, size: size * (tile ? 0.64 : 0.6)).foregroundColor(.white)
            }
        }
        .frame(width: size, height: size)
        .overlay(RoundedRectangle(cornerRadius: radius + 2, style: .continuous).stroke(ring ?? .clear, lineWidth: 2).padding(-1))
        .accessibilityHidden(true)
    }

    private var fill: LinearGradient {
        switch channel {
        case "all": return LinearGradient(colors: [Color(hex: 0xFFAD20)], startPoint: .top, endPoint: .bottom)
        case "whatsapp": return LinearGradient(colors: [Color(hex: 0x24D575), Color(hex: 0x00995C)], startPoint: .top, endPoint: .bottom)
        case "messenger": return LinearGradient(colors: [Color(hex: 0xFF508B), Color(hex: 0x854BFF), Color(hex: 0x0085FF)], startPoint: .topLeading, endPoint: .bottomTrailing)
        case "facebook": return LinearGradient(colors: [Color(hex: 0x429AFF), Color(hex: 0x0064E6)], startPoint: .top, endPoint: .bottom)
        case "instagram": return LinearGradient(colors: [Color(hex: 0xFFDF69), Color(hex: 0xFA4753), Color(hex: 0xC42CA1), Color(hex: 0x5744DC)], startPoint: .bottomLeading, endPoint: .topTrailing)
        default: return LinearGradient(colors: [Color(hex: 0x5D7081)], startPoint: .top, endPoint: .bottom)
        }
    }
}

/// One channel tab: the network's mark over its short name, with the unread-chat count.
struct SunriseChannels: View {
    let active: String
    let unread: (String) -> Int
    let s: SunriseColors
    let onChoose: (String) -> Void

    var body: some View {
        HStack(spacing: s.phone ? 6 : 3) {
            ForEach(SUNRISE_CHANNELS, id: \.id) { tab in
                let on = active == tab.id
                let brand = SunriseTheme.channelBrand(tab.id)
                let n = tab.id == "all" ? 0 : unread(tab.id)
                let ink: Color = s.phone && tab.id == "all" ? s.amber : (s.dark ? sunriseMix(.white, brand.brand, 0.36) : brand.label)
                let bg: Color = s.phone
                    ? (on ? s.accentSurface : (tab.id == "whatsapp" && n > 0 ? s.positiveSurface : s.subtle))
                    : (on ? s.mix(brand.brand, s.dark ? 0.19 : 0.13) : s.mix(brand.brand, 0.03))
                let radius: CGFloat = s.phone ? 12 : 10
                Button { onChoose(tab.id) } label: {
                    VStack(spacing: s.phone ? 4 : 3) {
                        if s.phone { SunriseChannelMark(id: tab.id, size: 21) } else { SunriseChannelGlyph(channel: tab.id, size: 30, tile: true) }
                        Text(tab.short).font(NeemaFont.manrope(ChatType.text, on ? .bold : .semibold)).foregroundColor(ink).lineLimit(1).fixedSize()
                    }
                    .padding(.horizontal, 2).padding(.vertical, 3)
                    .frame(maxWidth: .infinity, minHeight: 52)
                    .background(RoundedRectangle(cornerRadius: radius, style: .continuous).fill(bg))
                    .overlay(RoundedRectangle(cornerRadius: radius, style: .continuous).stroke(s.phone && on ? s.accentOutline : .clear))
                    .overlay(alignment: .top) {
                        if n > 0 {
                            Text(n > 99 ? "99+" : String(n)).font(NeemaFont.fixed(10, .bold))
                                .foregroundColor(s.phone ? Color(hex: 0x263E12) : (s.dark ? Color(hex: 0x0C3B2D) : .white))
                                .padding(.horizontal, 3).frame(minHeight: 13)
                                .background(Capsule().fill(s.phone ? SunriseTheme.lime : (s.dark ? Color(hex: 0x77E7BF) : Color(hex: 0x006D57))))
                                .overlay(Capsule().stroke(s.paper))
                                .offset(x: 18).padding(.top, s.phone ? 5 : 3)
                        }
                    }
                    .overlay(alignment: .bottom) {
                        if on && !s.phone {
                            UnevenRoundedRectangle(topLeadingRadius: 3, topTrailingRadius: 3).fill(brand.brand)
                                .frame(width: 24, height: 2)
                        }
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel((tab.id == "all" ? tab.label : "\(tab.label) (\(tab.short))") + (n > 0 ? ", \(n) unread" : ""))
                .accessibilityAddTraits(on ? .isSelected : [])
            }
        }
        .padding(.top, s.phone ? 0 : 5).padding(.bottom, s.phone ? 4 : 3)
    }
}

/// The toolbar: who handles the chat (Neema · Me · Team · Wait), then search,
/// select several and more filters — SunriseInbox.tsx OwnerFilters / InboxSearch.
struct SunriseToolbar: View {
    let handler: String
    let searchOpen: Bool
    let filtersOpen: Bool
    let s: SunriseColors
    let onHandler: (String) -> Void
    let onSearch: () -> Void
    let onSelect: () -> Void
    let onFilters: () -> Void

    var body: some View {
        HStack(spacing: s.phone ? 7 : 1) {
            HStack(spacing: 1) {
                ForEach(Sunrise.HANDLERS, id: \.key) { h in
                    let on = handler == h.key
                    let accent = SunriseTheme.handlerColor(h.key, dark: false)
                    let tone = SunriseTheme.handlerColor(h.key, dark: s.dark)
                    let lime = s.phone && h.key == "ai"
                    let bg: Color = !on ? .clear : (lime ? (s.dark ? s.positiveSurface : SunriseTheme.lime) : accent)
                    let fg: Color = !on ? tone : (lime ? (s.dark ? s.positiveInk : SunriseTheme.limeInk) : .white)
                    Button { onHandler(h.key) } label: {
                        Text(h.label).font(NeemaFont.manrope(ChatType.text, on ? .bold : .semibold)).foregroundColor(fg).lineLimit(1).fixedSize()
                            .frame(maxWidth: .infinity, minHeight: s.phone ? 29 : 34)
                            .background(RoundedRectangle(cornerRadius: s.phone ? 10 : 8, style: .continuous).fill(bg))
                            .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).stroke(on && lime && s.dark ? s.positiveIndicator : .clear))
                            .padding(on && !s.phone ? 2 : 0)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("\(h.label) · \(h.hint)")
                    .accessibilityAddTraits(on ? .isSelected : [])
                }
            }
            .padding(.horizontal, s.phone ? 3 : 0).padding(.vertical, s.phone ? 4 : 0)
            .frame(minHeight: s.phone ? 39 : 38)
            .background(RoundedRectangle(cornerRadius: 11, style: .continuous).fill(s.phone && s.dark ? s.paper : s.subtle))
            .overlay(RoundedRectangle(cornerRadius: 11, style: .continuous).stroke(s.phone && s.dark ? s.outline : .clear))
            .accessibilityElement(children: .contain)
            .accessibilityLabel("Handling the conversation")
            tool("magnifyingglass", "Search chats", expanded: searchOpen, handler: "ai", action: onSearch)
            tool("checklist", "Select several chats (or press and hold a chat)", expanded: false, handler: "yours", action: onSelect)
            tool("line.3.horizontal.decrease", "More filters", expanded: filtersOpen, handler: "team", action: onFilters)
        }
        .padding(.top, s.phone ? 0 : 2).padding(.bottom, s.phone ? 0 : 7)
    }

    @ViewBuilder private func tool(_ symbol: String, _ label: String, expanded: Bool, handler: String, action: @escaping () -> Void) -> some View {
        if s.phone {
            Button(action: action) {
                Image(systemName: symbol).font(.system(size: 13, weight: .medium)).foregroundColor(s.ink)
                    .frame(width: 34, height: 34)
                    .background(RoundedRectangle(cornerRadius: 11, style: .continuous).fill(expanded ? s.accentSurface : (s.dark ? s.subtle : s.paper)))
                    .overlay(RoundedRectangle(cornerRadius: 11, style: .continuous).stroke(expanded ? s.accentOutline : s.outline))
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(label)
        } else {
            // The desk's tinted circles: search teal, select amber, filter indigo.
            let accent = SunriseTheme.handlerColor(handler, dark: false)
            let tone = SunriseTheme.handlerColor(handler, dark: s.dark)
            Button(action: action) {
                Image(systemName: symbol).font(.system(size: 13, weight: .medium)).foregroundColor(expanded ? .white : tone)
                    .frame(width: 37, height: 37)
                    .background(Circle().fill(expanded ? accent : s.mix(tone, 0.09)))
                    .contentShape(Circle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(label)
        }
    }
}

/// The compact search the toolbar's search opens (the server searches names, phones and everything said).
struct SunriseSearchField: View {
    let value: String
    let s: SunriseColors
    var focused: FocusState<Bool>.Binding
    let onChange: (String) -> Void
    let onClose: () -> Void

    var body: some View {
        HStack(spacing: 7) {
            Image(systemName: "magnifyingglass").font(.system(size: 11, weight: .medium)).foregroundColor(s.phone ? s.mutedInk : s.teal)
            ZStack(alignment: .leading) {
                if value.isEmpty { Text("Search chats").font(NeemaFont.manrope(ChatType.text)).foregroundColor(s.mutedInk).lineLimit(1) }
                TextField("", text: Binding(get: { value }, set: { onChange($0) }))
                    .font(NeemaFont.manrope(s.phone ? 16 : 14)).foregroundColor(s.ink).tint(s.teal)
                    .textInputAutocapitalization(.never).autocorrectionDisabled()
                    .submitLabel(.search)
                    .focused(focused)
                    .accessibilityLabel("Search chats")
            }
            Button(action: onClose) {
                Image(systemName: "xmark").font(.system(size: 11, weight: .semibold)).foregroundColor(s.mutedInk).frame(width: 37, height: 38)
            }
            .buttonStyle(.plain)
            .accessibilityLabel(value.isEmpty ? "Close search" : "Clear search")
        }
        .padding(.leading, 10)
        .frame(height: 38)
        .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(s.subtle))
        .padding(.top, s.phone ? 5 : 7).padding(.bottom, 5)
    }
}

/// The phone's "Inbox" heading over the chats, with the channel in view.
struct SunriseInboxTitle: View {
    let channel: String
    let s: SunriseColors
    var prominent = false
    var body: some View {
        HStack(spacing: 6) {
            Text("Inbox").font(NeemaFont.manrope(prominent ? 22 : ChatType.name, .extrabold)).tracking(-0.55).foregroundColor(s.ink).accessibilityAddTraits(.isHeader)
            Spacer()
            HStack(spacing: 5) {
                Circle().fill(s.ink).frame(width: 5, height: 5)
                Text(channel == "all" ? "All channels" : channelStyle(channel).label).font(NeemaFont.manrope(ChatType.text)).foregroundColor(s.ink).lineLimit(1)
            }
            .padding(.horizontal, 8).padding(.vertical, 5)
            .background(Capsule().fill(s.scope))
        }
        .padding(.horizontal, 20).padding(.top, 15).padding(.bottom, 10)
    }
}

/// The grey strip under the bands while a work queue is open.
struct SunriseCaption: View {
    let text: String
    let s: SunriseColors
    var body: some View {
        Text(text).font(NeemaFont.manrope(ChatType.text, .medium)).foregroundColor(s.mutedInk)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 14).padding(.vertical, 6)
            .background(s.subtle)
    }
}

/// InboxHealth: offline / couldn't refresh, with Retry — rows on screen stay.
struct SunriseHealth: View {
    let text: String
    let onRetry: () -> Void
    var body: some View {
        let fg = Color(hex: 0x804400)
        HStack(spacing: 7) {
            Image(systemName: text.hasPrefix("Offline") ? "wifi.slash" : "arrow.clockwise").font(.system(size: 10, weight: .semibold)).foregroundColor(fg)
            Text(text).font(NeemaFont.manrope(ChatType.text)).foregroundColor(fg)
            Spacer()
            Button(action: onRetry) {
                Text("Retry").font(NeemaFont.manrope(ChatType.text, .bold)).underline().foregroundColor(fg).padding(.horizontal, 6).frame(minHeight: 32)
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Retry loading conversations")
        }
        .padding(.horizontal, 12).padding(.vertical, 6)
        .background(Color(hex: 0xFFF1D6))
    }
}

/// The customer at a glance (SunriseInbox.tsx CustomerFacts): country, lead stage
/// and who handles the chat — on the phone as small pills.
struct SunriseCustomerFacts: View {
    let conv: Conversation
    let stage: String
    let handler: Conversation
    let me: String?
    let s: SunriseColors

    var body: some View {
        FlowLayout(spacing: s.phone ? 6 : 9, lineSpacing: 4) {
            country
            stagePill
            handlerLabel
        }
    }

    @ViewBuilder private var country: some View {
        let iso = (conv.countryIso ?? "").trimmingCharacters(in: .whitespaces).uppercased()
        let flag = CustomerFacts.flagOf(iso)
        let name: String? = flag != nil ? Fmt.countryName(iso) : conv.country.flatMap { $0.trimmingCharacters(in: .whitespaces).isEmpty ? nil : $0 }
        if let name = name {
            HStack(spacing: s.phone ? 4 : 5) {
                if let f = flag { Text(f).font(.system(size: s.phone ? 11 : 15)) }
                Text(name).font(NeemaFont.manrope(ChatType.text, .semibold)).foregroundColor(s.phone ? s.amber : s.teal).lineLimit(1)
            }
            .frame(maxWidth: 150, alignment: .leading)
            .padding(.horizontal, s.phone ? 5 : 0)
            .background(RoundedRectangle(cornerRadius: 6, style: .continuous).fill(s.phone ? s.accentSurface : .clear))
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(name)
        }
    }

    private var stagePill: some View {
        let good = stage == "qualified" || stage == "won"
        let fg: Color = s.phone ? (stage == "contacted" ? s.infoInk : good ? s.positiveInk : s.mutedInk) : (good ? s.teal : s.mutedInk)
        let bg: Color = s.phone ? (stage == "contacted" ? s.infoSurface : good ? s.positiveSurface : s.subtle) : .clear
        let dot: Color = stage == "contacted" ? Color(hex: 0x409BF2)
            : (stage == "proposal" || stage == "negotiation") ? Color(hex: 0x9270F6)
            : stage == "lost" ? Color(hex: 0xEF5757) : fg
        return HStack(spacing: 4) {
            Circle().fill(dot).frame(width: s.phone ? 4 : 6, height: s.phone ? 4 : 6)
            Text(CustomerFacts.stageLabel(stage)).font(NeemaFont.manrope(ChatType.text, s.phone ? .bold : .medium)).foregroundColor(fg).lineLimit(1)
        }
        .padding(.horizontal, s.phone ? 5 : 0).padding(.vertical, s.phone ? 2 : 0)
        .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(bg))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Lead stage: \(CustomerFacts.stageLabel(stage))")
    }

    private var handlerLabel: some View {
        let h = CustomerFacts.handlingLabel(handler, agent: me)
        let color = h.mine ? s.amber : s.mutedInk
        return HStack(spacing: 4) {
            if handler.interceptMode == "ai" {
                Image(s.phone ? "InboxBrand" : "NeemaAgenticIcon").resizable().scaledToFill()
                    .frame(width: s.phone ? 12 : 14, height: s.phone ? 12 : 14)
                    .clipShape(RoundedRectangle(cornerRadius: s.phone ? 3 : 4, style: .continuous))
            } else {
                Image(systemName: "person").font(.system(size: 8, weight: .semibold)).foregroundColor(color)
            }
            Text(h.label).font(NeemaFont.manrope(ChatType.text, h.mine ? .bold : .medium)).foregroundColor(color).lineLimit(1)
        }
        .frame(maxWidth: 130, alignment: .leading)
        .padding(.horizontal, h.mine ? 7 : 0).padding(.vertical, h.mine ? 2 : 0)
        .background(RoundedRectangle(cornerRadius: 7, style: .continuous).fill(h.mine ? s.peach : .clear))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Handled by \(h.mine ? "you" : h.label)")
    }
}

/// One person in the Sunrise list: portrait with its channel, name, the customer's
/// facts, unread / repeat-buyer counts and a grey time, then the channel chips and
/// up to two lines of the last message.
struct SunriseRowView: View {
    let g: RowGroup
    let activeId: String
    let me: String?
    let selectMode: Bool
    let picked: Bool
    let claimed: Bool
    let s: SunriseColors
    let first: Bool
    let onOpen: (String) -> Void
    let onToggle: () -> Void
    let onHold: () -> Void

    var body: some View {
        let conv = g.siblings.first { $0.id == activeId } ?? g.rep
        let isActive = g.siblings.contains { $0.id == activeId }
        let hasUnread = g.unread > 0
        let multi = g.siblings.count > 1
        let name = Inbox.inboxName(conv)
        // Human pickup on ANY of this person's channels shows on the row.
        let handler = conv.interceptMode == "human" ? conv : (g.siblings.first { $0.interceptMode == "human" } ?? conv)
        let own = (conv.leadStage ?? "").trimmingCharacters(in: .whitespaces)
        let shared = (g.sharedStage ?? "").trimmingCharacters(in: .whitespaces)
        let stage = !own.isEmpty ? own : (!shared.isEmpty ? shared : "new")
        let orders = max(0, g.siblings.map { $0.ordersCount }.max() ?? 0)
        let heldHere = g.siblings.contains { $0.interceptMode == "human" }
        let followUp = g.siblings.contains { $0.followUpDue }
        let state = g.siblings.compactMap { $0.customerState }.first { Sunrise.CUSTOMER_STATE_WORD[$0] != nil }
        let bg: Color = s.dark ? ((picked || isActive) ? s.subtle : .clear)
            : picked ? Color(hex: 0xEEF6E5) : isActive ? Color(hex: 0xFDF6E9) : .clear
        let edge: Color = picked ? Palette.moss600 : isActive ? Palette.amber500 : .clear
        let avatar: CGFloat = s.phone ? 41 : 40

        HStack(alignment: .top, spacing: 0) {
            Rectangle().fill(edge).frame(width: 3)
            HStack(alignment: .top, spacing: 0) {
                if selectMode {
                    ZStack {
                        RoundedRectangle(cornerRadius: 6, style: .continuous).fill(picked ? Palette.moss600 : s.paper)
                        RoundedRectangle(cornerRadius: 6, style: .continuous).stroke(picked ? Palette.moss600 : Palette.sageRim)
                        if picked { Image(systemName: "checkmark").font(.system(size: 8, weight: .bold)).foregroundColor(.white) }
                    }
                    .frame(width: 18, height: 18)
                    .scaleEffect(picked ? 1 : 0.92)
                    .opacity(heldHere ? 1 : 0.45)
                    .padding(.top, 12).padding(.trailing, 12)
                }
                ZStack(alignment: .bottomTrailing) {
                    CustomerAvatarView(name: name, url: conv.avatarUrl, customerKey: conv.personId ?? conv.id, size: avatar)
                    SunriseChannelGlyph(channel: conv.channel, size: 21, ring: s.paper).offset(x: 2, y: 2)
                }
                .frame(width: avatar, height: avatar)
                Spacer().frame(width: 12)
                VStack(alignment: .leading, spacing: 0) {
                    HStack(spacing: 6) {
                        Text(name).font(NeemaFont.manrope(ChatType.name, hasUnread ? .extrabold : .semibold))
                            .tracking(s.phone ? -0.18 : 0).foregroundColor(s.ink).lineLimit(1)
                        Spacer(minLength: 0)
                        if hasUnread {
                            Text(g.unread > 99 ? "99+" : String(g.unread)).font(NeemaFont.fixed(10, .bold)).foregroundColor(.white).lineLimit(1)
                                .padding(.horizontal, 4).frame(minWidth: 18, minHeight: 18)
                                .background(Capsule().fill(SunriseTheme.unreadBadge))
                                .accessibilityLabel("\(g.unread) unread messages")
                        }
                        // Repeat-buyer badge: completed (paid) orders.
                        if orders > 0 {
                            Text(orders > 99 ? "99+" : String(orders)).font(NeemaFont.fixed(10, .bold)).foregroundColor(.white).lineLimit(1)
                                .padding(.horizontal, 4).frame(minWidth: 16, minHeight: 16)
                                .background(Capsule().fill(LinearGradient(colors: [Palette.amber500, Color(hex: 0xD97706)], startPoint: .topLeading, endPoint: .bottomTrailing)))
                                .accessibilityLabel("\(orders) completed order\(orders > 1 ? "s" : "")")
                        }
                        Text(g.lastAt.map { Fmt.timeAgo($0) } ?? "").font(NeemaFont.manrope(ChatType.text, hasUnread ? .bold : .medium))
                            .foregroundColor(s.time).lineLimit(1).fixedSize()
                    }
                    .frame(minHeight: s.phone ? 22 : 17)
                    Spacer().frame(height: s.phone ? 5 : 2)
                    SunriseCustomerFacts(conv: conv, stage: stage, handler: handler, me: me, s: s)
                    if multi || followUp || claimed || state != nil {
                        Spacer().frame(height: 4)
                        FlowLayout(spacing: 4, lineSpacing: 4) {
                            // One chip per linked channel; tapping opens THAT channel's thread.
                            if multi {
                                ForEach(g.siblings) { sib in
                                    let open = sib.id == activeId
                                    ChannelCodeChip(channel: sib.channel, open: open, dotted: sib.unread > 0 && !open)
                                        .contentShape(Rectangle())
                                        .onTapGesture { if !selectMode { onOpen(sib.id) } }
                                        .accessibilityLabel("Open \(channelStyle(sib.channel).label)")
                                }
                            }
                            if followUp { chip("Follow-up due", fg: Color(hex: 0x5145B7), bg: Color(hex: 0xF0EDFF)) }
                            if claimed { chip("Payment reported", fg: Color(hex: 0x874500), bg: Color(hex: 0xFFEDCD)) }
                            if let st = state, !(claimed && st == "paid_claim"), let word = Sunrise.CUSTOMER_STATE_WORD[st] {
                                let t = tintOf(Color(hex: 0xFFF7ED), Color(hex: 0x9A3412), Color(hex: 0xFDBA74), dark: s.dark)
                                Text(word).font(NeemaFont.manrope(ChatType.text, .semibold)).foregroundColor(t.fg).lineLimit(1)
                                    .padding(.horizontal, 6).padding(.vertical, 1)
                                    .background(RoundedRectangle(cornerRadius: 4).fill(t.bg)).roundedBorder(t.border, radius: 4)
                                    .accessibilityLabel("They said: \(word)")
                            }
                        }
                    }
                    Spacer().frame(height: 3)
                    Text((conv.lastMessagePreview?.trimmingCharacters(in: .whitespaces)).flatMap { $0.isEmpty ? nil : $0 } ?? "No messages yet")
                        .font(NeemaFont.manrope(ChatType.text, hasUnread ? .medium : .regular)).lineLimit(2)
                        .lineSpacing(s.phone ? 3 : 2)
                        .foregroundColor(hasUnread ? s.ink : s.mutedInk)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .padding(.leading, s.phone ? 14 : 13).padding(.trailing, s.phone ? 20 : 16)
            .padding(.vertical, s.phone ? 9 : 16)
        }
        .background(bg)
        .overlay(alignment: .top) {
            // A faint rule between chats: on the phone it starts under the name.
            if !first {
                Rectangle().fill(s.phone ? s.line.opacity(0.72) : s.ink.opacity(0.065)).frame(height: 1)
                    .padding(.leading, s.phone ? 69 : 16).padding(.trailing, s.phone ? 20 : 16)
            }
        }
        .contentShape(Rectangle())
        // Press and hold to start selecting — the WhatsApp gesture.
        .onTapGesture { if selectMode { onToggle() } else { onOpen(conv.id) } }
        .onLongPressGesture { if !selectMode { onHold() } }
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isButton)
        .accessibilityLabel("\(name), \(hasUnread ? "\(g.unread) unread, " : "")\(conv.lastMessagePreview ?? "")")
    }

    private func chip(_ text: String, fg: Color, bg: Color) -> some View {
        let t = s.dark ? darkTint(fg) : Tint(bg: bg, fg: fg, border: bg)
        return Text(text).font(NeemaFont.manrope(ChatType.text, .semibold)).foregroundColor(t.fg).lineLimit(1)
            .padding(.horizontal, 5).padding(.vertical, 2)
            .background(RoundedRectangle(cornerRadius: 6, style: .continuous).fill(t.bg))
    }
}
