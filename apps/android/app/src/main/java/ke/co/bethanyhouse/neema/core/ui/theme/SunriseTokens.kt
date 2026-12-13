package ke.co.bethanyhouse.neema.core.ui.theme

import androidx.compose.runtime.Composable
import androidx.compose.runtime.Immutable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.lerp
import androidx.compose.ui.platform.LocalConfiguration

/**
 * The Sunrise inbox's own colours (SunriseInbox.module.css custom properties).
 * The phone set is the light and dark Figma layouts (#460, `max-width:767px`);
 * the desk set is the tablet / desktop inbox.
 */
@Immutable
data class SunriseColors(
    val ink: Color,
    val mutedInk: Color,
    val paper: Color,
    val line: Color,
    val subtle: Color,
    val teal: Color,
    val amber: Color,
    val peach: Color,
    /** Phone: the band behind the queue tabs, channels and toolbar. */
    val surfaceControls: Color,
    val outline: Color,
    val scope: Color,
    val positiveInk: Color,
    val positiveSurface: Color,
    val positiveIndicator: Color,
    val infoSurface: Color,
    val infoInk: Color,
    val accentSurface: Color,
    val accentOutline: Color,
    val dark: Boolean,
    val phone: Boolean,
) {
    /** `.time`: grey, never the brand colour. */
    val time: Color get() = if (dark) Color(0xFFA5B2B7) else Color(0xFF68736F)

    /** color-mix(in srgb, [c] p%, paper). */
    fun mix(c: Color, p: Float): Color = lerp(paper, c, p)
}

object SunriseTheme {
    private val DeskLight = SunriseColors(
        ink = Color(0xFF18332B), mutedInk = Color(0xFF536B63), paper = Color.White, line = Color(0xFFE4EBE6),
        subtle = Color(0xFFF3F6F4), teal = Color(0xFF007761), amber = Color(0xFF9E4C00), peach = Color(0xFFFFF0D6),
        surfaceControls = Color.White, outline = Color(0xFFE4EBE6), scope = Color(0xFFF3F6F4),
        positiveInk = Color(0xFF007761), positiveSurface = Color(0xFFE6F3EF), positiveIndicator = Color(0xFF007761),
        infoSurface = Color(0xFFE9EFF1), infoInk = Color(0xFF405E6C), accentSurface = Color(0xFFFFF0D6), accentOutline = Color(0xFFE9CCA0),
        dark = false, phone = false,
    )
    private val DeskDark = DeskLight.copy(
        ink = Color(0xFFF3FAF6), mutedInk = Color(0xFFB2C7C2), paper = Color(0xFF101B30), line = Color(0xFF314359),
        subtle = Color(0xFF1D2C41), teal = Color(0xFF57E8BC), amber = Color(0xFFFFBF60), peach = Color(0xFF432F1D),
        surfaceControls = Color(0xFF101B30), outline = Color(0xFF314359), scope = Color(0xFF1D2C41),
        positiveInk = Color(0xFF57E8BC), positiveSurface = Color(0xFF193D39), positiveIndicator = Color(0xFF57E8BC),
        infoSurface = Color(0xFF253B4F), infoInk = Color(0xFFB7DDFA), accentSurface = Color(0xFF432F1D), accentOutline = Color(0xFF8A6439),
        dark = true,
    )
    private val PhoneLight = SunriseColors(
        ink = Color(0xFF202C24), mutedInk = Color(0xFF526357), paper = Color(0xFFFFFEFA), line = Color(0xFFE8E7DC),
        subtle = Color(0xFFF0EFE7), teal = Color(0xFF007761), amber = Color(0xFF7B4609), peach = Color(0xFFFFF0D6),
        surfaceControls = Color(0xFFF7F6F0), outline = Color(0xFFE8E7DC), scope = Color(0xFFEAF0EA),
        positiveInk = Color(0xFF365C1D), positiveSurface = Color(0xFFE8F7D9), positiveIndicator = Color(0xFF59952D),
        infoSurface = Color(0xFFE9EFF1), infoInk = Color(0xFF405E6C), accentSurface = Color(0xFFFFF0D6), accentOutline = Color(0xFFE9CCA0),
        dark = false, phone = true,
    )
    private val PhoneDark = PhoneLight.copy(
        ink = Color(0xFFF6F8FC), mutedInk = Color(0xFFB3BFCE), paper = Color(0xFF151A22), line = Color(0xFF414D5D),
        subtle = Color(0xFF2A333F), teal = Color(0xFF57E8BC), amber = Color(0xFFFFBF70), peach = Color(0xFF432F1D),
        surfaceControls = Color(0xFF212731), outline = Color(0xFF465669), scope = Color(0xFF2A3544),
        positiveInk = Color(0xFFCDFAAA), positiveSurface = Color(0xFF273A2B), positiveIndicator = Color(0xFFAAF16E),
        infoSurface = Color(0xFF253B4F), infoInk = Color(0xFFB7DDFA), accentSurface = Color(0xFF362C20), accentOutline = Color(0xFF8A6439),
        dark = true,
    )

    fun of(dark: Boolean, phone: Boolean): SunriseColors = when {
        phone && dark -> PhoneDark
        phone -> PhoneLight
        dark -> DeskDark
        else -> DeskLight
    }

    /** The web's phone breakpoint (`max-width:767px`), on the window's width. */
    @Composable
    fun isPhone(): Boolean = LocalConfiguration.current.screenWidthDp < 768

    @Composable
    fun colors(): SunriseColors = of(Neema.colors.isDark, isPhone())

    /** Queue tints: Chats teal, Repeat blue, Action red, Pending amber, Paid green. */
    fun queueColor(key: String, c: SunriseColors): Color = when (key) {
        "returning" -> if (c.dark) Color(0xFF91C5FF) else Color(0xFF175AB7)
        "attention" -> if (c.dark) Color(0xFFFFAAA4) else Color(0xFFA33331)
        "pending" -> c.amber
        "paid" -> if (c.dark) Color(0xFF77E9A7) else Color(0xFF007643)
        else -> c.teal
    }

    /** A channel button's brand and label ink (`.channels [data-source]`). */
    fun channelBrand(id: String): Pair<Color, Color> = when (id) {
        "whatsapp" -> Color(0xFF17AF68) to Color(0xFF087342)
        "facebook" -> Color(0xFF207BF0) to Color(0xFF105CC1)
        "messenger" -> Color(0xFF7953E7) to Color(0xFF613AB1)
        "instagram" -> Color(0xFFDD3786) to Color(0xFFA61A56)
        else -> Color(0xFFF5A30D) to Color(0xFF8C4B00)
    }

    /** Who handles it: the segmented control's accent (light) and tone (dark). */
    fun handlerColor(key: String, dark: Boolean): Color = when (key) {
        "ai" -> if (dark) Color(0xFF71E1C3) else Color(0xFF006C57)
        "yours" -> if (dark) Color(0xFFFFC584) else Color(0xFF994902)
        "team" -> if (dark) Color(0xFFB7C0FF) else Color(0xFF4956A8)
        else -> if (dark) Color(0xFFFFACBF) else Color(0xFFA23751)
    }

    /** The phone's Neema pill when pressed (#baf274) and the unread count it shares. */
    val Lime = Color(0xFFBAF274)
    val LimeInk = Color(0xFF293D1B)
    /** The phone's active Chats queue. */
    val ChatsAmber = Color(0xFFE9A23B)
    val ChatsAmberInk = Color(0xFF2B1C08)
    /** The unread-count badge on a row. */
    val UnreadBadge = Color(0xFF007B60)
}
