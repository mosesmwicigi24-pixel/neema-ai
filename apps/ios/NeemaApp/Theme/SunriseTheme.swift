import SwiftUI
import UIKit

/// The Sunrise inbox's own colours (SunriseInbox.module.css custom properties) —
/// Android's `SunriseTokens.kt`. The phone set is the light and dark Figma layouts
/// (#460, `max-width:767px`); the desk set is the iPad inbox.
struct SunriseColors {
    let ink: Color
    let mutedInk: Color
    let paper: Color
    let line: Color
    let subtle: Color
    let teal: Color
    let amber: Color
    let peach: Color
    /// Phone: the band behind the queue tabs, channels and toolbar.
    let surfaceControls: Color
    let outline: Color
    let scope: Color
    let positiveInk: Color
    let positiveSurface: Color
    let positiveIndicator: Color
    let infoSurface: Color
    let infoInk: Color
    let accentSurface: Color
    let accentOutline: Color
    let dark: Bool
    let phone: Bool

    /// `.time`: grey, never the brand colour.
    var time: Color { dark ? Color(hex: 0xA5B2B7) : Color(hex: 0x68736F) }

    /// color-mix(in srgb, `c` p, paper).
    func mix(_ c: Color, _ p: CGFloat) -> Color { sunriseMix(paper, c, p) }
}

/// Linear sRGB blend of `a` toward `b` by `t` (0…1).
func sunriseMix(_ a: Color, _ b: Color, _ t: CGFloat) -> Color {
    var ar: CGFloat = 0, ag: CGFloat = 0, ab: CGFloat = 0, aa: CGFloat = 0
    var br: CGFloat = 0, bg: CGFloat = 0, bb: CGFloat = 0, ba: CGFloat = 0
    UIColor(a).getRed(&ar, green: &ag, blue: &ab, alpha: &aa)
    UIColor(b).getRed(&br, green: &bg, blue: &bb, alpha: &ba)
    return Color(.sRGB, red: ar + (br - ar) * t, green: ag + (bg - ag) * t, blue: ab + (bb - ab) * t, opacity: aa + (ba - aa) * t)
}

enum SunriseTheme {
    static func of(dark: Bool, phone: Bool) -> SunriseColors {
        switch (phone, dark) {
        case (true, false):
            return SunriseColors(
                ink: Color(hex: 0x202C24), mutedInk: Color(hex: 0x526357), paper: Color(hex: 0xFFFEFA), line: Color(hex: 0xE8E7DC),
                subtle: Color(hex: 0xF0EFE7), teal: Color(hex: 0x007761), amber: Color(hex: 0x7B4609), peach: Color(hex: 0xFFF0D6),
                surfaceControls: Color(hex: 0xF7F6F0), outline: Color(hex: 0xE8E7DC), scope: Color(hex: 0xEAF0EA),
                positiveInk: Color(hex: 0x365C1D), positiveSurface: Color(hex: 0xE8F7D9), positiveIndicator: Color(hex: 0x59952D),
                infoSurface: Color(hex: 0xE9EFF1), infoInk: Color(hex: 0x405E6C), accentSurface: Color(hex: 0xFFF0D6), accentOutline: Color(hex: 0xE9CCA0),
                dark: false, phone: true)
        case (true, true):
            return SunriseColors(
                ink: Color(hex: 0xF6F8FC), mutedInk: Color(hex: 0xB3BFCE), paper: Color(hex: 0x151A22), line: Color(hex: 0x414D5D),
                subtle: Color(hex: 0x2A333F), teal: Color(hex: 0x57E8BC), amber: Color(hex: 0xFFBF70), peach: Color(hex: 0x432F1D),
                surfaceControls: Color(hex: 0x212731), outline: Color(hex: 0x465669), scope: Color(hex: 0x2A3544),
                positiveInk: Color(hex: 0xCDFAAA), positiveSurface: Color(hex: 0x273A2B), positiveIndicator: Color(hex: 0xAAF16E),
                infoSurface: Color(hex: 0x253B4F), infoInk: Color(hex: 0xB7DDFA), accentSurface: Color(hex: 0x362C20), accentOutline: Color(hex: 0x8A6439),
                dark: true, phone: true)
        case (false, false):
            return SunriseColors(
                ink: Color(hex: 0x18332B), mutedInk: Color(hex: 0x536B63), paper: .white, line: Color(hex: 0xE4EBE6),
                subtle: Color(hex: 0xF3F6F4), teal: Color(hex: 0x007761), amber: Color(hex: 0x9E4C00), peach: Color(hex: 0xFFF0D6),
                surfaceControls: .white, outline: Color(hex: 0xE4EBE6), scope: Color(hex: 0xF3F6F4),
                positiveInk: Color(hex: 0x007761), positiveSurface: Color(hex: 0xE6F3EF), positiveIndicator: Color(hex: 0x007761),
                infoSurface: Color(hex: 0xE9EFF1), infoInk: Color(hex: 0x405E6C), accentSurface: Color(hex: 0xFFF0D6), accentOutline: Color(hex: 0xE9CCA0),
                dark: false, phone: false)
        case (false, true):
            return SunriseColors(
                ink: Color(hex: 0xF3FAF6), mutedInk: Color(hex: 0xB2C7C2), paper: Color(hex: 0x101B30), line: Color(hex: 0x314359),
                subtle: Color(hex: 0x1D2C41), teal: Color(hex: 0x57E8BC), amber: Color(hex: 0xFFBF60), peach: Color(hex: 0x432F1D),
                surfaceControls: Color(hex: 0x101B30), outline: Color(hex: 0x314359), scope: Color(hex: 0x1D2C41),
                positiveInk: Color(hex: 0x57E8BC), positiveSurface: Color(hex: 0x193D39), positiveIndicator: Color(hex: 0x57E8BC),
                infoSurface: Color(hex: 0x253B4F), infoInk: Color(hex: 0xB7DDFA), accentSurface: Color(hex: 0x432F1D), accentOutline: Color(hex: 0x8A6439),
                dark: true, phone: false)
        }
    }

    /// Queue tints: Chats teal, Repeat blue, Action red, Pending amber, Paid green.
    static func queueColor(_ key: String, _ s: SunriseColors) -> Color {
        switch key {
        case "yours": return handlerColor(key, dark: s.dark)
        case "returning": return s.dark ? Color(hex: 0x91C5FF) : Color(hex: 0x175AB7)
        case "attention": return s.dark ? Color(hex: 0xFFAAA4) : Color(hex: 0xA33331)
        case "pending": return s.amber
        case "paid": return s.dark ? Color(hex: 0x77E9A7) : Color(hex: 0x007643)
        default: return s.teal
        }
    }

    /// A channel button's brand and label ink (`.channels [data-source]`).
    static func channelBrand(_ id: String) -> (brand: Color, label: Color) {
        switch id {
        case "whatsapp": return (Color(hex: 0x17AF68), Color(hex: 0x087342))
        case "facebook": return (Color(hex: 0x207BF0), Color(hex: 0x105CC1))
        case "messenger": return (Color(hex: 0x7953E7), Color(hex: 0x613AB1))
        case "instagram": return (Color(hex: 0xDD3786), Color(hex: 0xA61A56))
        default: return (Color(hex: 0xF5A30D), Color(hex: 0x8C4B00))
        }
    }

    /// Who handles it: the segmented control's accent (light) and tone (dark).
    static func handlerColor(_ key: String, dark: Bool) -> Color {
        switch key {
        case "ai": return dark ? Color(hex: 0x71E1C3) : Color(hex: 0x006C57)
        case "yours": return dark ? Color(hex: 0xFFC584) : Color(hex: 0x994902)
        case "team": return dark ? Color(hex: 0xB7C0FF) : Color(hex: 0x4956A8)
        default: return dark ? Color(hex: 0xFFACBF) : Color(hex: 0xA23751)
        }
    }

    static let lime = Color(hex: 0xBAF274)
    static let limeInk = Color(hex: 0x293D1B)
    static let chatsAmber = Color(hex: 0xE9A23B)
    static let chatsAmberInk = Color(hex: 0x2B1C08)
    static let unreadBadge = Color(hex: 0x007B60)
}
