package ke.co.bethanyhouse.neema.feature.conversations

import androidx.compose.runtime.Composable
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.sp
import ke.co.bethanyhouse.neema.core.ui.theme.NeemaFont

/** Base inbox sizes in sp so system and Neema text scaling still apply. */
object ChatType {
    /** Names and headings. */
    val name: TextUnit @Composable get() = if (isPhone()) 16.sp else 11.sp
    val nameLine: TextUnit @Composable get() = if (isPhone()) 21.sp else 15.sp
    /** Messages, previews, and conversation controls. */
    val text: TextUnit @Composable get() = if (isPhone()) 13.sp else 10.sp
    val textLine: TextUnit @Composable get() = if (isPhone()) 18.sp else 14.sp
    val note: TextUnit @Composable get() = if (isPhone()) 11.sp else 10.sp
    val noteStyle: TextStyle @Composable get() = TextStyle(
        fontFamily = NeemaFont, fontSize = note, lineHeight = if (isPhone()) 16.sp else 14.sp,
    )

    @Composable
    private fun isPhone(): Boolean = LocalConfiguration.current.smallestScreenWidthDp < 600
}
