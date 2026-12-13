package ke.co.bethanyhouse.neema.core.ui.components

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import coil.compose.AsyncImage
import kotlin.math.cos
import kotlin.math.sin

/**
 * components/ui/Avatar.tsx: a customer's photo when there is one, else a
 * stable, non-photographic portrait chosen from their key — never their name
 * or handle sent to an avatar service. A photo that fails falls back to the
 * portrait, and a new [url] never shows the previous customer's pixels.
 * Without a [customerKey] (staff) it is the initials disc ([Avatar]).
 */
@Composable
fun CustomerAvatar(name: String?, url: String?, customerKey: String?, size: Dp = 40.dp, modifier: Modifier = Modifier) {
    if (customerKey.isNullOrEmpty()) { Avatar(name, url, size, modifier); return }
    var failed by remember(url) { mutableStateOf(false) }
    Box(modifier.size(size).clip(CircleShape)) {
        CustomerPortrait(customerKey, Modifier.size(size))
        if (!url.isNullOrBlank() && !failed) AsyncImage(
            model = url, contentDescription = name, contentScale = ContentScale.Crop,
            onError = { failed = true },
            modifier = Modifier.size(size).clip(CircleShape),
        )
    }
}

/** The placeholder portrait: a head and shoulders in the palette's ink on its gradient. */
@Composable
fun CustomerPortrait(seed: String, modifier: Modifier = Modifier) {
    val (sky, base, ink) = Portraits.of(seed)
    Canvas(modifier) {
        val s = size.width / 40f
        // linear-gradient(150deg): 150° from "up", clockwise.
        val rad = Math.toRadians(150.0)
        val dx = (sin(rad) * size.width / 2).toFloat()
        val dy = (-cos(rad) * size.height / 2).toFloat()
        drawRect(Brush.linearGradient(listOf(sky, base), start = center - Offset(dx, dy), end = center + Offset(dx, dy)))
        drawCircle(ink, radius = 7f * s, center = Offset(20f * s, 15f * s))
        val body = Path().apply {
            moveTo(5f * s, 40f * s)
            cubicTo(5f * s, 30.7f * s, 11.7f * s, 25f * s, 20f * s, 25f * s)
            cubicTo(28.3f * s, 25f * s, 35f * s, 30.7f * s, 35f * s, 40f * s)
            close()
        }
        drawPath(body, ink)
    }
}

/** Avatar.tsx PORTRAITS and its seed hash, testable on the JVM. */
object Portraits {
    val PALETTE: List<Triple<Color, Color, Color>> = listOf(
        Triple(Color(0xFFE1F4EB), Color(0xFFB5DFCE), Color(0xFF398471)),
        Triple(Color(0xFFFEF0DA), Color(0xFFFFD799), Color(0xFFB56B22)),
        Triple(Color(0xFFE3EEFF), Color(0xFFC1D9FA), Color(0xFF5078B4)),
        Triple(Color(0xFFEEE9FC), Color(0xFFD7C9F6), Color(0xFF8063B5)),
        Triple(Color(0xFFFBE9EC), Color(0xFFF3C8D0), Color(0xFFBB6078)),
        Triple(Color(0xFFE3F4F6), Color(0xFFBCE1E8), Color(0xFF328294)),
    )

    /**
     * `hash = (Math.imul(31, hash) + char.charCodeAt(0)) >>> 0` over the seed's
     * code points (for…of), so the web and the apps pick the same portrait.
     */
    fun index(seed: String): Int {
        var hash = 0
        var i = 0
        while (i < seed.length) {
            val cp = seed.codePointAt(i)
            hash = 31 * hash + seed[i].code
            i += Character.charCount(cp)
        }
        return (hash.toUInt() % PALETTE.size.toUInt()).toInt()
    }

    fun of(seed: String): Triple<Color, Color, Color> = PALETTE[index(seed)]
}
