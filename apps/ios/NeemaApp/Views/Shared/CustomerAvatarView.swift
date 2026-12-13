import SwiftUI
import NeemaCore

/// components/ui/Avatar.tsx for customers: their photo when there is one, else a
/// stable, non-photographic portrait chosen from their key (`Portraits`) — never
/// their name sent to an avatar service. A photo that fails shows the portrait,
/// and a new `url` never shows the previous customer's pixels. Without a
/// `customerKey` (staff) it is the initials disc (`AvatarView`).
struct CustomerAvatarView: View {
    var name: String
    var url: String?
    var customerKey: String?
    var size: CGFloat

    var body: some View {
        if let key = customerKey, !key.isEmpty {
            ZStack {
                CustomerPortrait(seed: key)
                if let u = url, !u.isEmpty, let link = URL(string: u) {
                    AsyncImage(url: link) { phase in
                        if case .success(let img) = phase { img.resizable().scaledToFill() } else { Color.clear }
                    }
                    .id(u)
                }
            }
            .frame(width: size, height: size)
            .clipShape(Circle())
            .accessibilityHidden(true)
        } else {
            AvatarView(name: name, url: url, size: size)
        }
    }
}

/// The placeholder portrait: a head and shoulders in the palette's ink on its gradient.
struct CustomerPortrait: View {
    let seed: String

    var body: some View {
        let p = Portraits.PALETTE[Portraits.index(seed)]
        GeometryReader { g in
            let s = g.size.width / 40
            ZStack {
                // linear-gradient(150deg, sky, base)
                LinearGradient(colors: [Color(hex: p.sky), Color(hex: p.base)],
                               startPoint: UnitPoint(x: 0.25, y: 0.07), endPoint: UnitPoint(x: 0.75, y: 0.93))
                Path { path in
                    path.addEllipse(in: CGRect(x: 13 * s, y: 8 * s, width: 14 * s, height: 14 * s))
                    path.move(to: CGPoint(x: 5 * s, y: 40 * s))
                    path.addCurve(to: CGPoint(x: 20 * s, y: 25 * s), control1: CGPoint(x: 5 * s, y: 30.7 * s), control2: CGPoint(x: 11.7 * s, y: 25 * s))
                    path.addCurve(to: CGPoint(x: 35 * s, y: 40 * s), control1: CGPoint(x: 28.3 * s, y: 25 * s), control2: CGPoint(x: 35 * s, y: 30.7 * s))
                    path.closeSubpath()
                }
                .fill(Color(hex: p.ink))
            }
        }
        .aspectRatio(1, contentMode: .fit)
    }
}
