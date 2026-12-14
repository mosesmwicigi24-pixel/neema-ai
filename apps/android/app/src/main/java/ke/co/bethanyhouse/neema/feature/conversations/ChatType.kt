package ke.co.bethanyhouse.neema.feature.conversations

import androidx.compose.runtime.Composable
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.sp

/**
 * The two text sizes of the chats — the inbox list, the open conversation and
 * the customer panel — so a chat reads like the list it was opened from.
 *
 * Owner, 2026-12-14: "I want the fonts in [a chat] to be same like Neema's list
 * of chats, font size and type", keeping the list's size on a phone: names and
 * headings 16, every other text 13. On a tablet the chats keep the dashboard's
 * 11 / 10 (#476). The A−/A+ text-size setting still scales both.
 */
object ChatType {
    /** Names and headings. */
    val name: TextUnit @Composable get() = if (isPhone()) 16.sp else 11.sp
    val nameLine: TextUnit @Composable get() = if (isPhone()) 21.sp else 15.sp
    /** Every other text: messages, previews, chips, times, buttons. */
    val text: TextUnit @Composable get() = if (isPhone()) 13.sp else 10.sp
    val textLine: TextUnit @Composable get() = if (isPhone()) 18.sp else 14.sp

    @Composable
    private fun isPhone(): Boolean = LocalConfiguration.current.smallestScreenWidthDp < 600
}
