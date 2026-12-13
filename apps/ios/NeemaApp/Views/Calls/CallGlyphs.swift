import SwiftUI

/// The Calls history's glyphs, from the Neema Figma prototype's exported SVGs
/// (apps/web/public/calls/{light,dark}/ and desktop/returned.svg): each one's
/// own box, stroke width and its light / dark stroke colour — drawn with
/// SVGPath, no SF Symbols. Android `feature/calls/CallGlyphs.kt`.
enum CallGlyph: CaseIterable {
    case back, callback, chat, chevron, detailPhone, incoming, missed, notification, phone, play, reply, wave, returned

    private var spec: (box: CGFloat, stroke: CGFloat, light: UInt32, dark: UInt32, d: String) {
        switch self {
        case .back: return (16, 1.1, 0x304D3E, 0xD4E0EF, "M8 12.6667L3.33333 8L8 3.33333M3.33333 8H13.3333")
        case .callback: return (18, 1.2375, 0x794700, 0xFFC77E, "M5.25 2.25H3C2.80109 2.25 2.61032 2.32902 2.46967 2.46967C2.32902 2.61032 2.25 2.80109 2.25 3C2.25 10.05 7.95 15.75 15 15.75C15.1989 15.75 15.3897 15.671 15.5303 15.5303C15.671 15.3897 15.75 15.1989 15.75 15V12.75L12 11.25L10.5 12.75C8.16903 11.6978 6.30224 9.83097 5.25 7.5L6.75 6L5.25 2.25Z")
        case .chat: return (15, 1.03125, 0x202C24, 0xF6F8FC, "M12.5 6.875C12.5 8.03532 12.0391 9.14812 11.2186 9.96859C10.3981 10.7891 9.28532 11.25 8.125 11.25H3.125L4.0625 9.375C3.89835 8.82099 3.84492 8.24006 3.90528 7.6654C3.96563 7.09074 4.13859 6.5336 4.41426 6.02578C4.68993 5.51796 5.06293 5.06941 5.51196 4.70574C5.96098 4.34207 6.47724 4.0704 7.03125 3.90625C7.58526 3.7421 8.16619 3.68867 8.74085 3.74903C9.31551 3.80938 9.87265 3.98234 10.3805 4.25801C10.8883 4.53368 11.3368 4.90668 11.7005 5.3557C12.0642 5.80473 12.3358 6.32099 12.5 6.875Z")
        case .chevron: return (14, 0.9625, 0x586459, 0xAEBBCC, "M5.25 3.5L8.75 7L5.25 10.5")
        case .detailPhone: return (15, 1.03125, 0x2C2110, 0x231704, "M4.375 1.875H2.5C2.33424 1.875 2.17527 1.94085 2.05806 2.05806C1.94085 2.17527 1.875 2.33424 1.875 2.5C1.875 8.375 6.625 13.125 12.5 13.125C12.6658 13.125 12.8247 13.0592 12.9419 12.9419C13.0592 12.8247 13.125 12.6658 13.125 12.5V10.625L10 9.375L8.75 10.625C6.80753 9.74814 5.25186 8.19247 4.375 6.25L5.625 5L4.375 1.875Z")
        case .incoming: return (23, 1.58125, 0x365C1D, 0xCDFAAA, "M21.0833 2.875L14.375 9.58333M19.1667 9.58333H14.375V4.79167M21.0833 16.1958V19.0708C21.0847 19.3395 21.0295 19.6055 20.9214 19.8514C20.8134 20.0974 20.6548 20.3179 20.456 20.4987C20.2572 20.6794 20.0226 20.8163 19.7675 20.9005C19.5123 20.9847 19.2423 21.0144 18.975 20.9875C15.0355 20.3531 11.3962 18.4928 8.5746 15.6712C5.75303 12.8497 3.89278 9.21038 3.25833 5.27083C3.18374 4.98256 3.17734 4.68088 3.23963 4.38971C3.30193 4.09853 3.43121 3.82587 3.61722 3.59336C3.80323 3.36085 4.04086 3.17487 4.31126 3.05018C4.58166 2.92548 4.87739 2.86551 5.175 2.875H8.05C8.51223 2.86977 8.96078 3.03178 9.31299 3.33116C9.66521 3.63054 9.89736 4.04713 9.96667 4.50417L10.6375 7.09167C10.7585 7.43781 10.7777 7.8114 10.6928 8.16812C10.6078 8.52483 10.4223 8.84969 10.1583 9.10417L8.9125 10.35C10.264 12.7016 12.215 14.6527 14.5667 16.0042L15.8125 14.7583C16.067 14.4943 16.3918 14.3088 16.7486 14.2239C17.1053 14.139 17.4789 14.1582 17.825 14.2792L20.4125 14.95C20.7868 15.2645 21.0268 15.7102 21.0833 16.1958Z")
        case .missed: return (23, 1.58125, 0xA92139, 0xFF929F, "M15.3333 2.875L20.125 7.66667M20.125 2.875L15.3333 7.66667M21.0833 16.1958V19.0708C21.0847 19.3395 21.0295 19.6055 20.9214 19.8514C20.8134 20.0974 20.6548 20.3179 20.456 20.4987C20.2572 20.6794 20.0226 20.8163 19.7675 20.9005C19.5123 20.9847 19.2423 21.0144 18.975 20.9875C15.0355 20.3531 11.3962 18.4928 8.5746 15.6712C5.75303 12.8497 3.89278 9.21038 3.25833 5.27083C3.18374 4.98256 3.17734 4.68088 3.23963 4.38971C3.30193 4.09853 3.43121 3.82587 3.61722 3.59336C3.80323 3.36085 4.04086 3.17487 4.31126 3.05018C4.58166 2.92548 4.87739 2.86551 5.175 2.875H8.05C8.51223 2.86977 8.96078 3.03178 9.31299 3.33116C9.66521 3.63054 9.89736 4.04713 9.96667 4.50417L10.6375 7.09167C10.7585 7.43781 10.7777 7.8114 10.6928 8.16812C10.6078 8.52483 10.4223 8.84969 10.1583 9.10417L8.9125 10.35C10.264 12.7016 12.215 14.6527 14.5667 16.0042L15.8125 14.7583C16.067 14.4943 16.3918 14.3088 16.7486 14.2239C17.1053 14.139 17.4789 14.1582 17.825 14.2792L20.4125 14.95C20.7868 15.2645 21.0268 15.7102 21.0833 16.1958Z")
        case .notification: return (16, 1.1, 0x405C69, 0xB3DAFB, "M6.66667 14C6.66667 14.3536 6.80714 14.6928 7.05719 14.9428C7.30724 15.1929 7.64638 15.3333 8 15.3333C8.35362 15.3333 8.69276 15.1929 8.94281 14.9428C9.19286 14.6928 9.33333 14.3536 9.33333 14M12 5.33333C12 4.27247 11.5786 3.25505 10.8284 2.50491C10.0783 1.75476 9.06087 1.33333 8 1.33333C6.93913 1.33333 5.92172 1.75476 5.17157 2.50491C4.42143 3.25505 4 4.27247 4 5.33333C4 10 2 10 2 11.3333H14C14 10 12 10 12 5.33333Z")
        case .phone: return (18, 1.2375, 0x304D3E, 0xD4E0EF, "M5.25 2.25H3C2.80109 2.25 2.61032 2.32902 2.46967 2.46967C2.32902 2.61032 2.25 2.80109 2.25 3C2.25 10.05 7.95 15.75 15 15.75C15.1989 15.75 15.3897 15.671 15.5303 15.5303C15.671 15.3897 15.75 15.1989 15.75 15V12.75L12 11.25L10.5 12.75C8.16903 11.6978 6.30224 9.83097 5.25 7.5L6.75 6L5.25 2.25Z")
        case .play: return (15, 1.03125, 0x405C69, 0xB3DAFB, "M5 3.125L12.5 7.5L5 11.875V3.125Z")
        case .reply: return (15, 1.03125, 0x794700, 0xFFC77E, "M5.625 10.625L1.875 6.875L5.625 3.125M1.875 6.875H8.125C9.11956 6.875 10.0734 7.27009 10.7767 7.97335C11.4799 8.67661 11.875 9.63044 11.875 10.625V11.875")
        case .wave: return (19, 1.30625, 0x586459, 0xAEBBCC, "M2.375 7.91667V11.0833M5.54167 5.54167V13.4583M9.5 2.375V16.625M13.4583 5.54167V13.4583M16.625 7.91667V11.0833")
        case .returned: return (22, 1.2375, 0x365C1D, 0xCDFAAA, "M6.41667 2.75H3.66667C3.42355 2.75 3.19039 2.84658 3.01849 3.01849C2.84658 3.19039 2.75 3.42355 2.75 3.66667C2.75 12.2833 9.71667 19.25 18.3333 19.25C18.5764 19.25 18.8096 19.1534 18.9815 18.9815C19.1534 18.8096 19.25 18.5764 19.25 18.3333V15.5833L14.6667 13.75L12.8333 15.5833C9.98437 14.2973 7.70273 12.0156 6.41667 9.16667L8.25 7.33333L6.41667 2.75Z")
        }
    }

    var box: CGFloat { spec.box }
    var stroke: CGFloat { spec.stroke }
    var d: String { spec.d }
    /// The stroke colour the Figma gives it in this theme.
    func color(dark: Bool) -> Color { Color(hex: dark ? spec.dark : spec.light) }
}

/// A glyph's path scaled from its own box into the frame.
struct CallGlyphShape: Shape {
    let glyph: CallGlyph
    func path(in rect: CGRect) -> Path {
        let s = min(rect.width, rect.height) / glyph.box
        return SVGPath.path(glyph.d).applying(CGAffineTransform(translationX: rect.minX, y: rect.minY).scaledBy(x: s, y: s))
    }
}

/// A Figma glyph at its own size, in the theme's colour unless `tint` says otherwise.
struct CallGlyphIcon: View {
    let glyph: CallGlyph
    var tint: Color? = nil
    @Environment(\.neema) private var c
    var body: some View {
        CallGlyphShape(glyph: glyph)
            .stroke(tint ?? glyph.color(dark: c.isDark), style: StrokeStyle(lineWidth: glyph.stroke, lineCap: .round, lineJoin: .round))
            .frame(width: glyph.box, height: glyph.box)
            .accessibilityHidden(true)
    }
}

/// CallsView.module.css's `--calls-*` tokens: the Figma prototype's light and dark Calls workspace.
struct CallsColors {
    let bg, card, tab, active, ink, sub, line, hairline: Color
    let positive, positiveFill, danger, dangerLine, dangerFill, dangerIcon: Color
    let information, accent, accentFill: Color
    let button = Color(hex: 0xE9A23B)
    let buttonInk = Color(hex: 0x281B08)

    static let light = CallsColors(
        bg: Color(hex: 0xFFFEFA), card: Color(hex: 0xF6F5EE), tab: Color(hex: 0xF0EFE7), active: Color(hex: 0xE8EEE8),
        ink: Color(hex: 0x202C24), sub: Color(hex: 0x526357), line: Color(hex: 0xE4E3D9), hairline: Color(hex: 0xEEEDE4),
        positive: Color(hex: 0x365C1D), positiveFill: Color(hex: 0xE8F7D9),
        danger: Color(hex: 0xA62840), dangerLine: Color(hex: 0xEFC7CF), dangerFill: Color(hex: 0xFCF5F6), dangerIcon: Color(hex: 0xFAE3E7),
        information: Color(hex: 0x527886), accent: Color(hex: 0x7B4609), accentFill: Color(hex: 0xFFF0D6)
    )
    static let dark = CallsColors(
        bg: Color(hex: 0x151A22), card: Color(hex: 0x212731), tab: Color(hex: 0x212731), active: Color(hex: 0x2A3544),
        ink: Color(hex: 0xF6F8FC), sub: Color(hex: 0xB3BFCE), line: Color(hex: 0x414D5D), hairline: Color(hex: 0x343E4C),
        positive: Color(hex: 0xCDFAAA), positiveFill: Color(hex: 0x273A2B),
        danger: Color(hex: 0xFFA1AF), dangerLine: Color(hex: 0x704754), dangerFill: Color(hex: 0x271F29), dangerIcon: Color(hex: 0x432D38),
        information: Color(hex: 0x92C8E3), accent: Color(hex: 0xFFBF70), accentFill: Color(hex: 0x362C20)
    )
    static func of(dark: Bool) -> CallsColors { dark ? .dark : .light }
}
