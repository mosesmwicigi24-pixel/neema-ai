import UIKit

/// Base inbox sizes. Use NeemaFont.manrope so the Text size setting and
/// Dynamic Type continue to scale them.
enum ChatType {
    private static var phone: Bool { UIDevice.current.userInterfaceIdiom == .phone }
    /// Names and headings.
    static var name: CGFloat { phone ? 16 : 11 }
    /// Messages, previews, and conversation controls.
    static var text: CGFloat { phone ? 13 : 10 }
    static var note: CGFloat { phone ? 11 : 10 }
}
