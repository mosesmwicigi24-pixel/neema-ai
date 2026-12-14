import UIKit

/// The two text sizes of the chats — the inbox list, the open conversation and
/// the customer panel — so a chat reads like the list it was opened from.
///
/// Owner, 2026-12-14: "I want the fonts in [a chat] to be same like Neema's list
/// of chats, font size and type", keeping the list's size on a phone: names and
/// headings 16, every other text 13. On an iPad the chats keep the dashboard's
/// 11 / 10 (#476). Built with NeemaFont.manrope, so the Text size setting still scales them.
enum ChatType {
    private static var phone: Bool { UIDevice.current.userInterfaceIdiom == .phone }
    /// Names and headings.
    static var name: CGFloat { phone ? 16 : 11 }
    /// Every other text: messages, previews, chips, times, buttons.
    static var text: CGFloat { phone ? 13 : 10 }
}
