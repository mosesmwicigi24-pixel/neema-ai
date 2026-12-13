package ke.co.bethanyhouse.neema.feature.calls

import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import ke.co.bethanyhouse.neema.core.ui.theme.Neema

/** CallsView.module.css's `--calls-*` tokens: the Figma prototype's light and dark Calls workspace. */
internal data class CallsColors(
    val bg: Color,
    val card: Color,
    val tab: Color,
    val active: Color,
    val ink: Color,
    val sub: Color,
    val line: Color,
    val hairline: Color,
    val positive: Color,
    val positiveFill: Color,
    val danger: Color,
    val dangerLine: Color,
    val dangerFill: Color,
    val dangerIcon: Color,
    val information: Color,
    val accent: Color,
    val accentFill: Color,
    val button: Color = Color(0xFFE9A23B),
    val buttonInk: Color = Color(0xFF281B08),
)

internal val CallsLight = CallsColors(
    bg = Color(0xFFFFFEFA), card = Color(0xFFF6F5EE), tab = Color(0xFFF0EFE7), active = Color(0xFFE8EEE8),
    ink = Color(0xFF202C24), sub = Color(0xFF526357), line = Color(0xFFE4E3D9), hairline = Color(0xFFEEEDE4),
    positive = Color(0xFF365C1D), positiveFill = Color(0xFFE8F7D9),
    danger = Color(0xFFA62840), dangerLine = Color(0xFFEFC7CF), dangerFill = Color(0xFFFCF5F6), dangerIcon = Color(0xFFFAE3E7),
    information = Color(0xFF527886), accent = Color(0xFF7B4609), accentFill = Color(0xFFFFF0D6),
)

internal val CallsDark = CallsColors(
    bg = Color(0xFF151A22), card = Color(0xFF212731), tab = Color(0xFF212731), active = Color(0xFF2A3544),
    ink = Color(0xFFF6F8FC), sub = Color(0xFFB3BFCE), line = Color(0xFF414D5D), hairline = Color(0xFF343E4C),
    positive = Color(0xFFCDFAAA), positiveFill = Color(0xFF273A2B),
    danger = Color(0xFFFFA1AF), dangerLine = Color(0xFF704754), dangerFill = Color(0xFF271F29), dangerIcon = Color(0xFF432D38),
    information = Color(0xFF92C8E3), accent = Color(0xFFFFBF70), accentFill = Color(0xFF362C20),
)

internal val callsColors: CallsColors
    @Composable get() = if (Neema.colors.isDark) CallsDark else CallsLight
