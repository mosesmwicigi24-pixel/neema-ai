package ke.co.bethanyhouse.neema.feature.conversations

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.hoverable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsHoveredAsState
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.outlined.*
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.lerp
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import ke.co.bethanyhouse.neema.R
import ke.co.bethanyhouse.neema.core.model.Conversation
import ke.co.bethanyhouse.neema.core.model.InboxSummary
import ke.co.bethanyhouse.neema.core.ui.components.CustomerAvatar
import ke.co.bethanyhouse.neema.core.ui.components.channelStyle
import ke.co.bethanyhouse.neema.core.ui.onSecondaryClick
import ke.co.bethanyhouse.neema.core.ui.theme.NeemaFont
import ke.co.bethanyhouse.neema.core.ui.theme.Palette
import ke.co.bethanyhouse.neema.core.ui.theme.SunriseColors
import ke.co.bethanyhouse.neema.core.ui.theme.SunriseTheme
import ke.co.bethanyhouse.neema.core.util.Fmt

/**
 * The Pending / Paid payment desk (SunriseInbox.tsx PaymentList), supplied by
 * the payment-review screen: the counts its queue tabs show, and what opens in
 * place of the chat list. Without one, those two queues are not offered.
 */
@Immutable
class PaymentDesk(
    /** People with a pending report; null while unknown (loading, partial, failed). */
    val pending: Int?,
    /** People with a confirmed payment; null while unknown. */
    val paid: Int?,
    /** Older Hub orders not yet checked: the Paid count reads "N+". */
    val paidMore: Boolean = false,
    /** Conversations whose customer reported a payment ("Payment reported" on the row). */
    val claims: Set<String> = emptySet(),
    val content: @Composable (paid: Boolean, modifier: Modifier) -> Unit,
)

val LocalPaymentDesk = staticCompositionLocalOf<PaymentDesk?> { null }

/** Channel tabs (Email + SMS hidden for now — no traffic yet, as on the web). */
internal val SUNRISE_CHANNELS = listOf(
    Triple("all", "All channels", "All"),
    Triple("whatsapp", "WhatsApp Business", "WA"),
    Triple("facebook", "Facebook", "FB"),
    Triple("messenger", "Messenger", "MSG"),
    Triple("instagram", "Instagram", "IG"),
)

private fun queueIcon(key: String): ImageVector = when (key) {
    "returning" -> Icons.Outlined.HowToReg
    "attention" -> Icons.Outlined.PanTool
    "pending" -> Icons.Outlined.AccountBalanceWallet
    "paid" -> Icons.Outlined.Verified
    else -> Icons.Outlined.Forum
}

/**
 * The tablet's Sunrise masthead: the warm gradient with the plant banner,
 * "Inbox" (or "Payment review") and the live count. Phones have the shell's
 * Sunrise bar instead.
 */
@Composable
internal fun SunriseMast(title: String, live: Int?, s: SunriseColors, content: @Composable ColumnScope.() -> Unit) {
    val bg = if (s.dark) Brush.linearGradient(listOf(Color(0xFF1B2638), Color(0xFF3C302F)))
    else Brush.linearGradient(0f to Color(0xFFFFFBF7), 0.65f to Color(0xFFFBF1E8), 1f to Color(0xFFF4E4D5))
    Column(Modifier.fillMaxWidth().background(bg).padding(start = 13.dp, end = 13.dp, bottom = 10.dp)) {
        Box(Modifier.fillMaxWidth().heightIn(min = 88.dp)) {
            Image(
                painterResource(R.drawable.neema_inbox_plant), null, contentScale = ContentScale.Fit,
                modifier = Modifier.align(Alignment.CenterEnd).padding(end = 10.dp).size(90.dp, 78.dp).alpha(0.3f),
            )
            Row(Modifier.align(Alignment.CenterStart).padding(horizontal = 6.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(title, fontSize = ChatType.name, lineHeight = ChatType.nameLine, fontWeight = FontWeight.Bold, letterSpacing = (-0.6).sp, color = s.ink)
                if (live != null) {
                    Spacer(Modifier.width(13.dp))
                    LivePill(live, s, phone = false)
                }
            }
        }
        content()
    }
}

/** "N live": human-held conversations across all channels. */
@Composable
internal fun LivePill(n: Int, s: SunriseColors, phone: Boolean) {
    val fg = if (phone) s.positiveInk else s.teal
    Row(
        Modifier.clip(RoundedCornerShape(14.dp)).background(if (phone) s.positiveSurface else s.paper)
            .then(if (phone) Modifier else Modifier.border(1.dp, s.line, RoundedCornerShape(14.dp)))
            .padding(horizontal = 8.dp, vertical = if (phone) 5.dp else 3.dp)
            .semantics(mergeDescendants = true) { contentDescription = "$n live — human-held conversations across all channels" },
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.size(6.dp).clip(CircleShape).background(if (phone) s.positiveIndicator else fg))
        Spacer(Modifier.width(if (phone) 5.dp else 6.dp))
        Text("$n live", fontSize = ChatType.text, lineHeight = ChatType.textLine, fontWeight = FontWeight.SemiBold, color = fg, maxLines = 1, softWrap = false)
    }
}

/** The five queues: icon and count over a short label, each in its own colour. */
@Composable
internal fun SunriseQueueTabs(
    queues: List<SunriseQueue>, active: String, counts: (String) -> String, s: SunriseColors, compactInbox: Boolean = false, onChoose: (String) -> Unit,
) {
    val phone = s.phone
    Row(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(if (phone) 15.dp else 14.dp)).background(if (compactInbox) s.surfaceControls else s.paper)
            .border(1.dp, if (phone) s.outline else s.line, RoundedCornerShape(if (phone) 15.dp else 14.dp))
            .padding(if (phone) 4.dp else 3.dp),
        horizontalArrangement = Arrangement.spacedBy(if (phone) 4.dp else 2.dp),
    ) {
        queues.forEach { q ->
            val on = q.key == active
            val color = SunriseTheme.queueColor(q.key, s)
            val chats = q.key == "all"
            val count = counts(q.key)
            val shape = RoundedCornerShape(if (phone) 11.dp else 9.dp)
            val fill: Modifier = when {
                !on && compactInbox -> Modifier.background(s.mix(color, 0.11f), shape)
                !on -> Modifier
                chats && phone -> Modifier.background(SunriseTheme.ChatsAmber, shape)
                chats -> Modifier.padding(vertical = 3.dp, horizontal = 2.dp)
                    .background(Brush.linearGradient(listOf(Color(0xFF196150), Color(0xFF134535))), RoundedCornerShape(8.dp))
                phone -> Modifier.background(s.mix(color, 0.13f), shape)
                else -> Modifier.padding(vertical = 3.dp, horizontal = 2.dp).background(s.mix(color, 0.13f), RoundedCornerShape(8.dp))
            }
            val labelInk = when { on && chats && phone -> SunriseTheme.ChatsAmberInk; on && chats -> Color.White; else -> color }
            val countInk = when { on && chats && phone -> SunriseTheme.ChatsAmberInk; on && chats -> Color.White; else -> s.ink }
            Box(
                Modifier.weight(1f).heightIn(min = if (phone) 48.dp else 44.dp).clip(shape).then(fill)
                    .clickable(role = Role.Tab, onClickLabel = q.label) { onChoose(q.key) }
                    .semantics(mergeDescendants = true) {
                        selected = on
                        contentDescription = q.label + if (count == "–") ", count unavailable" else ", $count"
                    },
                contentAlignment = Alignment.Center,
            ) {
                Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(if (phone) 3.dp else 1.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(if (phone) 4.dp else 3.dp)) {
                        if (phone) Icon(queueIcon(q.key), null, tint = if (on && chats) SunriseTheme.ChatsAmberInk else color, modifier = Modifier.size(15.dp))
                        else Box(
                            Modifier.size(20.dp).clip(RoundedCornerShape(6.dp)).background(
                                if (on && chats) Brush.linearGradient(listOf(Color.White.copy(alpha = 0.14f), Color.White.copy(alpha = 0.04f)))
                                else Brush.linearGradient(listOf(s.mix(color, 0.06f), s.mix(color, 0.17f))),
                            ),
                            contentAlignment = Alignment.Center,
                        ) { Icon(queueIcon(q.key), null, tint = if (on && chats) Color(0xFFE9FFF5) else color, modifier = Modifier.size(16.dp)) }
                        Text(count, fontSize = ChatType.text, lineHeight = ChatType.textLine, fontWeight = if (phone) FontWeight.ExtraBold else FontWeight.Bold, color = countInk, maxLines = 1, softWrap = false)
                    }
                    Text(
                        q.short, fontSize = ChatType.text, lineHeight = ChatType.textLine, fontWeight = if (on) FontWeight.Bold else FontWeight.Medium,
                        color = labelInk, maxLines = 1, softWrap = false,
                    )
                }
                // The tablet's active underline (amber under Chats).
                if (on && !phone) Box(
                    Modifier.align(Alignment.BottomCenter).padding(bottom = 3.dp).fillMaxWidth(0.22f).height(2.dp)
                        .clip(RoundedCornerShape(topStart = 3.dp, topEnd = 3.dp)).background(if (chats) Color(0xFFFAB32E) else color),
                )
            }
        }
    }
}

/** One channel tab: the network's mark over its short name, with the unread-chat count. */
@Composable
internal fun SunriseChannels(
    active: String, unread: (String) -> Int, s: SunriseColors, more: (@Composable () -> Unit)? = null, onChoose: (String) -> Unit,
) {
    Row(Modifier.fillMaxWidth().padding(top = if (s.phone) 0.dp else 5.dp, bottom = if (s.phone) 4.dp else 3.dp), horizontalArrangement = Arrangement.spacedBy(if (s.phone) 6.dp else 3.dp)) {
        SUNRISE_CHANNELS.forEach { (id, label, short) ->
            val on = active == id
            val (brand, labelInk) = SunriseTheme.channelBrand(id)
            val n = if (id == "all") 0 else unread(id)
            val ink = when {
                s.phone && id == "all" -> s.amber
                s.dark -> lerp(Color.White, brand, 0.36f)
                else -> labelInk
            }
            val shape = RoundedCornerShape(if (s.phone) 12.dp else 10.dp)
            val bg = when {
                s.phone && on -> s.accentSurface
                s.phone && id == "whatsapp" && n > 0 -> s.positiveSurface
                s.phone -> s.subtle
                on -> s.mix(brand, if (s.dark) 0.19f else 0.13f)
                else -> s.mix(brand, 0.03f)
            }
            Box(
                Modifier.weight(1f).heightIn(min = 52.dp).clip(shape).background(bg)
                    .then(if (s.phone) Modifier.border(1.dp, if (on) s.accentOutline else Color.Transparent, shape) else Modifier)
                    .clickable(role = Role.Tab, onClickLabel = label) { onChoose(id) }
                    .semantics(mergeDescendants = true) {
                        selected = on
                        contentDescription = (if (id == "all") label else "$label ($short)") + if (n > 0) ", $n unread" else ""
                    },
            ) {
                Column(Modifier.align(Alignment.Center).padding(horizontal = 2.dp, vertical = 3.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                    if (s.phone) ChannelMark(id, 21.dp) else ChannelGlyph(id, 30.dp, roundedTile = true)
                    Spacer(Modifier.height(if (s.phone) 4.dp else 3.dp))
                    Text(short, fontSize = ChatType.text, lineHeight = ChatType.textLine, fontWeight = if (on) FontWeight.Bold else FontWeight.SemiBold, color = ink, maxLines = 1, softWrap = false)
                }
                if (n > 0) Box(Modifier.align(Alignment.TopCenter).padding(top = if (s.phone) 5.dp else 3.dp).offset(x = 18.dp)) {
                    val (badgeBg, badgeFg) = when {
                        s.phone -> SunriseTheme.Lime to Color(0xFF263E12)
                        s.dark -> Color(0xFF77E7BF) to Color(0xFF0C3B2D)
                        else -> Color(0xFF006D57) to Color.White
                    }
                    Text(
                        if (n > 99) "99+" else "$n", fontSize = 10.sp, lineHeight = 14.sp, fontWeight = FontWeight.Bold, color = badgeFg, maxLines = 1,
                        modifier = Modifier.clip(RoundedCornerShape(12.dp)).background(badgeBg).border(1.dp, s.paper, RoundedCornerShape(12.dp)).padding(horizontal = 3.dp),
                    )
                }
                if (on && !s.phone) Box(
                    Modifier.align(Alignment.BottomCenter).fillMaxWidth(0.42f).height(2.dp).clip(RoundedCornerShape(topStart = 3.dp, topEnd = 3.dp))
                        .background(channelStripe(id) ?: SolidColor(brand)),
                )
            }
        }
        more?.invoke()
    }
}

private fun channelStripe(id: String): Brush? = when (id) {
    "messenger" -> Brush.horizontalGradient(listOf(Color(0xFF2685FF), Color(0xFF864AF6), Color(0xFFEE538F)))
    "instagram" -> Brush.horizontalGradient(listOf(Color(0xFFF6A627), Color(0xFFED3878), Color(0xFF8843CA)))
    else -> null
}

/** The phone's Figma channel marks (the PNGs in public/inbox); "All" is the amber grid tile. */
@Composable
internal fun ChannelMark(id: String, size: Dp) {
    val res = when (id) {
        "whatsapp" -> R.drawable.inbox_whatsapp
        "facebook" -> R.drawable.inbox_facebook
        "messenger" -> R.drawable.inbox_messenger
        "instagram" -> R.drawable.inbox_instagram
        else -> null
    }
    if (res != null) Image(painterResource(res), null, contentScale = ContentScale.Fit, modifier = Modifier.size(size))
    else ChannelGlyph(id, size, roundedTile = true)
}

/** SunriseInbox.tsx ChannelIcon: the network's glyph in white on its brand gradient. */
@Composable
internal fun ChannelGlyph(channel: String, size: Dp, roundedTile: Boolean = false, ring: Color? = null) {
    val square = channel == "all" || channel == "instagram"
    val shape = if (square) RoundedCornerShape(if (roundedTile) size * 0.3f else 6.dp) else CircleShape
    val fill: Brush = when (channel) {
        "all" -> SolidColor(Color(0xFFFFAD20))
        "whatsapp" -> Brush.verticalGradient(listOf(Color(0xFF24D575), Color(0xFF00995C)))
        "messenger" -> Brush.linearGradient(listOf(Color(0xFFFF508B), Color(0xFF854BFF), Color(0xFF0085FF)))
        "facebook" -> Brush.verticalGradient(listOf(Color(0xFF429AFF), Color(0xFF0064E6)))
        "instagram" -> Brush.radialGradient(
            listOf(Color(0xFFFFDF69), Color(0xFFFA4753), Color(0xFFC42CA1), Color(0xFF5744DC)),
            center = Offset.Unspecified,
        )
        else -> SolidColor(Color(0xFF5D7081))
    }
    Box(
        Modifier.size(size).then(if (ring != null) Modifier.border(2.dp, ring, shape) else Modifier).clip(shape).background(fill)
            .then(if (ring != null) Modifier.padding(2.dp) else Modifier),
        contentAlignment = Alignment.Center,
    ) {
        val glyph = if (channel == "all") Icons.Outlined.GridView else ChannelIcons.of(channel)
        if (glyph != null) Icon(glyph, null, tint = if (channel == "all") Color(0xFF302400) else Color.White, modifier = Modifier.size(size * if (roundedTile) 0.64f else 0.6f))
    }
}

/**
 * The toolbar: who handles the chat (Neema · Me · Team · Wait), then search,
 * select several and more filters — SunriseInbox.tsx OwnerFilters / InboxSearch.
 */
@Composable
internal fun SunriseToolbar(
    handler: String, searchOpen: Boolean, filtersOpen: Boolean, s: SunriseColors,
    onHandler: (String) -> Unit, onSearch: () -> Unit, onSelect: () -> Unit, onFilters: () -> Unit,
) {
    Row(Modifier.fillMaxWidth().padding(top = if (s.phone) 0.dp else 2.dp, bottom = if (s.phone) 0.dp else 7.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(if (s.phone) 7.dp else 1.dp)) {
        val ownerShape = RoundedCornerShape(11.dp)
        Row(
            Modifier.weight(1f).heightIn(min = if (s.phone) 39.dp else 38.dp).clip(ownerShape)
                .background(if (s.phone && s.dark) s.paper else s.subtle)
                .then(if (s.phone && s.dark) Modifier.border(1.dp, s.outline, ownerShape) else Modifier)
                .padding(horizontal = if (s.phone) 3.dp else 0.dp, vertical = if (s.phone) 4.dp else 0.dp)
                .semantics { contentDescription = "Handling the conversation" },
            horizontalArrangement = Arrangement.spacedBy(1.dp), verticalAlignment = Alignment.CenterVertically,
        ) {
            Sunrise.HANDLERS.forEach { (key, label, hint) ->
                val on = handler == key
                val accent = SunriseTheme.handlerColor(key, false)
                val tone = SunriseTheme.handlerColor(key, s.dark)
                val lime = s.phone && key == "ai"
                val (bg, fg) = when {
                    !on -> Color.Transparent to tone
                    lime && s.dark -> s.positiveSurface to s.positiveInk
                    lime -> SunriseTheme.Lime to SunriseTheme.LimeInk
                    else -> accent to Color.White
                }
                Box(
                    Modifier.weight(1f).heightIn(min = if (s.phone) 29.dp else 38.dp).clip(RoundedCornerShape(10.dp))
                        .then(if (on && !s.phone) Modifier.padding(2.dp) else Modifier)
                        .background(bg, RoundedCornerShape(if (on && !s.phone) 8.dp else 10.dp))
                        .then(if (on && lime && s.dark) Modifier.border(1.dp, s.positiveIndicator, RoundedCornerShape(10.dp)) else Modifier)
                        .clickable(role = Role.Button, onClickLabel = hint) { onHandler(key) }
                        .semantics(mergeDescendants = true) { selected = on; contentDescription = "$label · $hint" },
                    contentAlignment = Alignment.Center,
                ) {
                    Text(label, fontSize = ChatType.text, lineHeight = ChatType.textLine, fontWeight = if (on) FontWeight.Bold else FontWeight.SemiBold, color = fg, maxLines = 1, softWrap = false)
                }
            }
        }
        ToolButton(Icons.Outlined.Search, if (searchOpen) "Search chats (open)" else "Search chats", searchOpen, "search", s, onSearch)
        ToolButton(Icons.Outlined.Checklist, "Select several chats (or press and hold a chat)", false, "select", s, onSelect)
        ToolButton(Icons.Outlined.FilterList, "More filters", filtersOpen, "filter", s, onFilters)
    }
}

@Composable
private fun ToolButton(icon: ImageVector, label: String, expanded: Boolean, tool: String, s: SunriseColors, onClick: () -> Unit) {
    if (s.phone) {
        val shape = RoundedCornerShape(11.dp)
        Box(
            Modifier.size(34.dp).clip(shape).background(if (expanded) s.accentSurface else if (s.dark) s.subtle else s.paper)
                .border(1.dp, if (expanded) s.accentOutline else s.outline, shape)
                .clickable(role = Role.Button, onClickLabel = label, onClick = onClick)
                .semantics { contentDescription = label },
            contentAlignment = Alignment.Center,
        ) { Icon(icon, null, tint = s.ink, modifier = Modifier.size(18.dp)) }
    } else {
        // The desk's tinted circles: search teal, select amber, filter indigo.
        val handler = when (tool) { "search" -> "ai"; "select" -> "yours"; else -> "team" }
        val accent = SunriseTheme.handlerColor(handler, false)
        val tone = SunriseTheme.handlerColor(handler, s.dark)
        Box(
            Modifier.size(37.dp, 38.dp).clip(CircleShape).background(if (expanded) accent else s.mix(tone, 0.09f))
                .clickable(role = Role.Button, onClickLabel = label, onClick = onClick)
                .semantics { contentDescription = label },
            contentAlignment = Alignment.Center,
        ) { Icon(icon, null, tint = if (expanded) Color.White else tone, modifier = Modifier.size(19.dp)) }
    }
}

/** The compact search field the toolbar's search opens (the server searches names, phones and everything said). */
@Composable
internal fun SunriseSearchField(value: String, s: SunriseColors, focus: FocusRequester, onChange: (String) -> Unit, onClose: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().padding(top = if (s.phone) 5.dp else 7.dp, bottom = 5.dp).height(38.dp).clip(RoundedCornerShape(10.dp))
            .background(s.subtle).padding(start = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(Icons.Outlined.Search, null, tint = if (s.phone) s.mutedInk else s.teal, modifier = Modifier.size(16.dp))
        Spacer(Modifier.width(7.dp))
        Box(Modifier.weight(1f)) {
            if (value.isEmpty()) Text("Search chats", fontSize = ChatType.text, color = s.mutedInk, maxLines = 1)
            BasicTextField(
                value = value, onValueChange = onChange, singleLine = true,
                textStyle = TextStyle(fontFamily = NeemaFont, fontSize = if (s.phone) 14.sp else 12.sp, color = s.ink), cursorBrush = SolidColor(s.teal),
                modifier = Modifier.fillMaxWidth().focusRequester(focus).semantics { contentDescription = "Search chats" },
            )
        }
        Box(
            Modifier.size(37.dp, 38.dp).clickable(role = Role.Button, onClickLabel = if (value.isEmpty()) "Close search" else "Clear search", onClick = onClose),
            contentAlignment = Alignment.Center,
        ) { Icon(Icons.Outlined.Close, if (value.isEmpty()) "Close search" else "Clear search", tint = s.mutedInk, modifier = Modifier.size(17.dp)) }
    }
}

/** The phone's "Inbox" heading over the chats, with the channel in view. */
@Composable
internal fun SunriseInboxTitle(channel: String, s: SunriseColors, prominent: Boolean = false) {
    Row(Modifier.fillMaxWidth().padding(start = 20.dp, end = 20.dp, top = 15.dp, bottom = 10.dp), verticalAlignment = Alignment.CenterVertically) {
        Text("Inbox", fontSize = if (prominent) 22.sp else ChatType.name, lineHeight = if (prominent) 28.sp else ChatType.nameLine, fontWeight = FontWeight.ExtraBold, letterSpacing = (-0.55).sp, color = s.ink, modifier = Modifier.weight(1f))
        Row(
            Modifier.clip(RoundedCornerShape(20.dp)).background(s.scope).padding(horizontal = 8.dp, vertical = 5.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(Modifier.size(5.dp).clip(CircleShape).background(s.ink))
            Spacer(Modifier.width(5.dp))
            Text(
                if (channel == "all") "All channels" else channelLabel(channel), fontSize = ChatType.text, lineHeight = ChatType.textLine, color = s.ink, maxLines = 1,
            )
        }
    }
}

/** The grey strip under the bands while a work queue is open. */
@Composable
internal fun SunriseCaption(text: String, s: SunriseColors) {
    Text(
        text, fontSize = ChatType.text, lineHeight = ChatType.textLine, fontWeight = FontWeight.Medium, color = s.mutedInk,
        modifier = Modifier.fillMaxWidth().background(s.subtle).padding(horizontal = 14.dp, vertical = 6.dp),
    )
}

/** InboxHealth: offline / couldn't refresh, with Retry — rows on screen stay. */
@Composable
internal fun SunriseHealth(text: String, onRetry: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().background(Color(0xFFFFF1D6)).padding(horizontal = 12.dp, vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(if (text.startsWith("Offline")) Icons.Outlined.WifiOff else Icons.Outlined.Refresh, null, tint = Color(0xFF804400), modifier = Modifier.size(15.dp))
        Spacer(Modifier.width(7.dp))
        Text(text, fontSize = ChatType.text, lineHeight = ChatType.textLine, color = Color(0xFF804400), modifier = Modifier.weight(1f))
        Text(
            "Retry", fontSize = ChatType.text, fontWeight = FontWeight.Bold, color = Color(0xFF804400),
            textDecoration = androidx.compose.ui.text.style.TextDecoration.Underline,
            modifier = Modifier.heightIn(min = 32.dp).clip(RoundedCornerShape(6.dp)).clickable(onClickLabel = "Retry loading conversations", onClick = onRetry)
                .padding(horizontal = 6.dp, vertical = 8.dp),
        )
    }
}

/**
 * The customer at a glance (SunriseInbox.tsx CustomerFacts): country, lead
 * stage and who handles the chat — on the phone as small pills.
 */
@Composable
internal fun CustomerFactsLine(conv: Conversation, stage: String, handler: Conversation, me: String?, s: SunriseColors) {
    FlowRowCompat(spacing = if (s.phone) 6.dp else 9.dp) {
        val iso = conv.countryIso?.trim()?.uppercase()
        val country = if (iso != null && Regex("^[A-Z]{2}$").matches(iso)) Fmt.countryName(iso) else conv.country?.trim()?.ifEmpty { null }
        if (country != null) {
            val flag = CustomerFacts.flagOf(iso)
            Row(
                (if (s.phone) Modifier.clip(RoundedCornerShape(6.dp)).background(s.accentSurface).padding(horizontal = 5.dp) else Modifier)
                    .semantics(mergeDescendants = true) { contentDescription = country },
                verticalAlignment = Alignment.CenterVertically,
            ) {
                if (flag != null) {
                    Text(flag, fontSize = if (s.phone) 9.sp else 13.sp, lineHeight = 13.sp)
                    Spacer(Modifier.width(if (s.phone) 4.dp else 5.dp))
                }
                Text(
                    country, fontSize = ChatType.text, lineHeight = ChatType.textLine, fontWeight = FontWeight.SemiBold, color = if (s.phone) s.amber else s.teal,
                    maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.widthIn(max = 130.dp),
                )
            }
        }
        StagePill(stage, s)
        HandlerLabel(handler, me, s)
    }
}

@Composable
private fun StagePill(stage: String, s: SunriseColors) {
    val (fg, bg) = when {
        s.phone && stage == "contacted" -> s.infoInk to s.infoSurface
        s.phone && (stage == "qualified" || stage == "won") -> s.positiveInk to s.positiveSurface
        s.phone -> s.mutedInk to s.subtle
        stage == "qualified" || stage == "won" -> s.teal to Color.Transparent
        else -> s.mutedInk to Color.Transparent
    }
    val dot = when (stage) {
        "contacted" -> Color(0xFF409BF2)
        "proposal", "negotiation" -> Color(0xFF9270F6)
        "lost" -> Color(0xFFEF5757)
        else -> fg
    }
    Row(
        (if (s.phone) Modifier.clip(RoundedCornerShape(8.dp)).background(bg).padding(horizontal = 5.dp, vertical = 2.dp) else Modifier)
            .semantics(mergeDescendants = true) { contentDescription = "Lead stage: ${CustomerFacts.stageLabel(stage)}" },
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.size(if (s.phone) 4.dp else 6.dp).clip(CircleShape).background(dot))
        Spacer(Modifier.width(4.dp))
        Text(
            CustomerFacts.stageLabel(stage), fontSize = ChatType.text, lineHeight = ChatType.textLine,
            fontWeight = if (s.phone) FontWeight.Bold else FontWeight.Medium, color = fg, maxLines = 1,
        )
    }
}

@Composable
private fun HandlerLabel(handler: Conversation, me: String?, s: SunriseColors) {
    val h = CustomerFacts.handlingLabel(handler, me)
    val color = if (h.mine) s.amber else s.mutedInk
    Row(
        (if (h.mine) Modifier.clip(RoundedCornerShape(7.dp)).background(s.peach).padding(horizontal = 7.dp, vertical = 2.dp) else Modifier)
            .semantics(mergeDescendants = true) { contentDescription = "Handled by ${if (h.mine) "you" else h.label}" },
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (handler.interceptMode == "ai") Image(
            painterResource(if (s.phone) R.drawable.inbox_brand else R.drawable.neema_agentic_icon), null,
            modifier = Modifier.size(if (s.phone) 12.dp else 14.dp).clip(RoundedCornerShape(if (s.phone) 3.dp else 4.dp)),
        ) else Icon(Icons.Outlined.Person, null, tint = color, modifier = Modifier.size(13.dp))
        Spacer(Modifier.width(4.dp))
        Text(h.label, fontSize = ChatType.text, lineHeight = ChatType.textLine, fontWeight = if (h.mine) FontWeight.Bold else FontWeight.Medium, color = color, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.widthIn(max = 110.dp))
    }
}

/**
 * One person in the Sunrise list: portrait with its channel, name, the
 * customer's facts, unread / repeat-buyer counts and a grey time, then the
 * channel chips and up to two lines of the last message.
 */
@OptIn(ExperimentalFoundationApi::class)
@Composable
internal fun SunriseRow(
    g: RowGroup, activeId: String, me: String?, selectMode: Boolean, picked: Boolean, claimed: Boolean, s: SunriseColors,
    first: Boolean, onOpen: (String) -> Unit, onToggle: () -> Unit, onHold: () -> Unit,
) {
    val conv = g.siblings.find { it.id == activeId } ?: g.rep
    val isActive = g.siblings.any { it.id == activeId }
    val hasUnread = g.unread > 0
    val multi = g.siblings.size > 1
    val name = inboxName(conv)
    // Human pickup on ANY of this person's channels shows on the row.
    val handler = if (conv.interceptMode == "human") conv else g.siblings.find { it.interceptMode == "human" } ?: conv
    val stage = conv.leadStage?.trim()?.ifEmpty { null } ?: g.sharedStage?.trim()?.ifEmpty { null } ?: "new"
    val orders = g.siblings.maxOf { it.ordersCount }.coerceAtLeast(0)
    val heldHere = g.siblings.any { it.interceptMode == "human" }
    val followUp = g.siblings.any { it.followUpDue }
    val state = g.siblings.firstNotNullOfOrNull { it.customerState?.takeIf { v -> v in Sunrise.CUSTOMER_STATE_WORD } }

    val hover = remember { MutableInteractionSource() }
    val hovered by hover.collectIsHoveredAsState()
    val bg = when {
        s.dark && (picked || isActive || hovered) -> s.subtle
        picked -> Color(0xFFEEF6E5)
        isActive -> Color(0xFFFDF6E9)
        hovered -> Color(0xFFFBFAF6)
        else -> Color.Transparent
    }
    val edge = when { picked -> Palette.Moss600; isActive -> Palette.Amber500; else -> Color.Transparent }
    val line = s.line
    val ink = s.ink
    Row(
        Modifier.fillMaxWidth()
            .drawBehind {
                // A faint rule between chats: on the phone it starts under the name.
                if (!first) {
                    val start = if (s.phone) 69.dp.toPx() else 16.dp.toPx()
                    val end = size.width - (if (s.phone) 20.dp else 16.dp).toPx()
                    drawLine(
                        if (s.phone) line.copy(alpha = 0.72f) else ink.copy(alpha = 0.065f),
                        Offset(start, 0f), Offset(end, 0f), strokeWidth = 1.dp.toPx(),
                    )
                }
            }
            .background(bg)
            .hoverable(hover)
            .onSecondaryClick { if (!selectMode) onHold() }
            .combinedClickable(
                interactionSource = hover, indication = androidx.compose.foundation.LocalIndication.current,
                onClick = { if (selectMode) onToggle() else onOpen(conv.id) },
                onLongClick = { if (!selectMode) onHold() },
            )
            .height(IntrinsicSize.Min),
    ) {
        Box(Modifier.width(3.dp).fillMaxHeight().background(edge))
        Row(
            Modifier.weight(1f).padding(
                start = if (s.phone) 14.dp else 13.dp, end = if (s.phone) 20.dp else 16.dp,
                top = if (s.phone) 9.dp else 16.dp, bottom = if (s.phone) 9.dp else 16.dp,
            ),
            verticalAlignment = Alignment.Top,
        ) {
            if (selectMode) Box(
                Modifier.padding(top = 12.dp, end = 12.dp).alpha(if (heldHere) 1f else 0.45f).size(18.dp)
                    .graphicsLayer { val k = if (picked) 1f else 0.92f; scaleX = k; scaleY = k }
                    .clip(RoundedCornerShape(6.dp)).background(if (picked) Palette.Moss600 else s.paper)
                    .border(1.dp, if (picked) Palette.Moss600 else Palette.SageRim, RoundedCornerShape(6.dp)),
                contentAlignment = Alignment.Center,
            ) { if (picked) Icon(Icons.Filled.Check, null, tint = Color.White, modifier = Modifier.size(12.dp)) }
            val avatar = if (s.phone) 41.dp else 40.dp
            Box(Modifier.size(avatar + 2.dp)) {
                CustomerAvatar(name, conv.avatarUrl, conv.personId ?: conv.id, avatar)
                Box(Modifier.align(Alignment.BottomEnd).offset(2.dp, 2.dp)) { ChannelGlyph(conv.channel, 21.dp, ring = s.paper) }
            }
            Spacer(Modifier.width(12.dp))
            Column(Modifier.weight(1f)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        name, fontSize = ChatType.name, lineHeight = ChatType.nameLine,
                        letterSpacing = if (s.phone) (-0.18).sp else 0.sp,
                        fontWeight = if (hasUnread) FontWeight.ExtraBold else FontWeight.SemiBold, color = s.ink,
                        maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f),
                    )
                    if (hasUnread) Text(
                        if (g.unread > 99) "99+" else "${g.unread}", fontSize = 10.sp, lineHeight = 14.sp, textAlign = TextAlign.Center, fontWeight = FontWeight.Bold, color = Color.White,
                        modifier = Modifier.padding(start = 6.dp).defaultMinSize(minWidth = 18.dp, minHeight = 18.dp).clip(RoundedCornerShape(50))
                            .background(SunriseTheme.UnreadBadge).padding(horizontal = 4.dp, vertical = 4.dp)
                            .semantics { contentDescription = "${g.unread} unread messages" },
                    )
                    // Repeat-buyer badge: completed (paid) orders.
                    if (orders > 0) Text(
                        if (orders > 99) "99+" else "$orders", fontSize = 10.sp, lineHeight = 14.sp, textAlign = TextAlign.Center, fontWeight = FontWeight.Bold, color = Color.White,
                        modifier = Modifier.padding(start = 6.dp).defaultMinSize(minWidth = 16.dp, minHeight = 16.dp).clip(RoundedCornerShape(50))
                            .background(Brush.linearGradient(listOf(Palette.Amber500, Palette.Amber600))).padding(horizontal = 4.dp, vertical = 3.5.dp)
                            .semantics { contentDescription = "$orders completed order${if (orders > 1) "s" else ""}" },
                    )
                    Text(
                        g.lastAt?.let { Fmt.timeAgo(it) } ?: "", fontSize = ChatType.text,
                        fontWeight = if (hasUnread) FontWeight.Bold else FontWeight.Medium,
                        color = s.time, maxLines = 1, softWrap = false, modifier = Modifier.padding(start = 6.dp),
                    )
                }
                Spacer(Modifier.height(if (s.phone) 5.dp else 2.dp))
                CustomerFactsLine(conv, stage, handler, me, s)
                val chips = multi || followUp || claimed || state != null
                if (chips) {
                    Spacer(Modifier.height(4.dp))
                    FlowRowCompat(spacing = 4.dp) {
                        // One chip per linked channel; tapping opens THAT channel's thread.
                        if (multi) g.siblings.forEach { sib ->
                            val st = channelStyle(sib.channel)
                            val open = sib.id == activeId
                            Box {
                                Text(
                                    CH_SHORT[sib.channel] ?: st.label, fontSize = ChatType.text, fontWeight = FontWeight.Bold,
                                    color = if (open) Color.White else ink(st.color), maxLines = 1,
                                    modifier = Modifier.clip(RoundedCornerShape(4.dp)).background(if (open) st.color else st.color.copy(alpha = if (s.dark) 0.16f else 0.08f))
                                        .border(1.dp, if (open) st.color else st.color.copy(alpha = if (s.dark) 0.45f else 0.2f), RoundedCornerShape(4.dp))
                                        .then(if (!selectMode) Modifier.clickable(onClickLabel = "Open ${sib.channel}") { onOpen(sib.id) } else Modifier)
                                        .padding(horizontal = 6.dp, vertical = 1.dp),
                                )
                                if (sib.unread > 0 && !open) Box(Modifier.align(Alignment.TopEnd).offset(3.dp, (-3).dp).size(6.dp).clip(CircleShape).background(Palette.Moss600))
                            }
                        }
                        if (followUp) RowChip("Follow-up due", Color(0xFF5145B7), Color(0xFFF0EDFF), s)
                        if (claimed) RowChip("Payment reported", Color(0xFF874500), Color(0xFFFFEDCD), s)
                        if (state != null && !(claimed && state == "paid_claim")) {
                            val t = tint(Color(0xFFFFF7ED), Color(0xFF9A3412), Color(0xFFFDBA74))
                            Text(
                                Sunrise.CUSTOMER_STATE_WORD.getValue(state), fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = t.fg, maxLines = 1,
                                modifier = Modifier.clip(RoundedCornerShape(4.dp)).background(t.bg).border(1.dp, t.border, RoundedCornerShape(4.dp))
                                    .padding(horizontal = 6.dp, vertical = 1.dp)
                                    .semantics { contentDescription = "They said: ${Sunrise.CUSTOMER_STATE_WORD.getValue(state)}" },
                            )
                        }
                    }
                }
                Spacer(Modifier.height(3.dp))
                Text(
                    conv.lastMessagePreview?.takeIf { it.isNotBlank() } ?: "No messages yet",
                    fontSize = ChatType.text, lineHeight = ChatType.textLine, maxLines = 2, overflow = TextOverflow.Ellipsis,
                    color = if (hasUnread) s.ink else s.mutedInk, fontWeight = if (hasUnread) FontWeight.Medium else FontWeight.Normal,
                )
            }
        }
    }
}

@Composable
private fun RowChip(text: String, fg: Color, bg: Color, s: SunriseColors) {
    val t = if (s.dark) darkTint(fg) else Tint(bg, fg, bg)
    Text(
        text, fontSize = ChatType.text, lineHeight = ChatType.textLine, fontWeight = FontWeight.SemiBold, color = t.fg, maxLines = 1,
        modifier = Modifier.clip(RoundedCornerShape(6.dp)).background(t.bg).padding(horizontal = 5.dp, vertical = 2.dp),
    )
}

/** The counts a queue tab shows: the server's for the chat queues, the desk's for Pending / Paid. */
internal fun queueCount(key: String, summary: InboxSummary?, desk: PaymentDesk?): String = when (key) {
    "pending" -> Sunrise.countLabel(desk?.pending)
    "paid" -> Sunrise.countLabel(desk?.paid, desk?.paidMore == true)
    else -> Sunrise.countLabel(Sunrise.countOf(key, summary))
}
