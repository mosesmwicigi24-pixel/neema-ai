package ke.co.bethanyhouse.neema.feature.conversations

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.OpenInNew
import androidx.compose.material.icons.filled.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import ke.co.bethanyhouse.neema.core.model.Conversation
import ke.co.bethanyhouse.neema.core.ui.components.Avatar
import ke.co.bethanyhouse.neema.core.ui.components.channelStyle
import ke.co.bethanyhouse.neema.core.ui.theme.ChannelColors
import ke.co.bethanyhouse.neema.core.ui.theme.Neema
import ke.co.bethanyhouse.neema.core.ui.theme.TabularNums
import ke.co.bethanyhouse.neema.core.util.Fmt

// The open conversation's header (web #458 / #434: SunriseInbox.tsx
// ThreadIdentity + SalesSummary, ConversationsView.tsx headerControls): who
// the customer is — photo with their country's flag, name (tap for the
// profile), country and lead stage, the channel, their number and who is
// handling it — then Note, the one hand-off control (Intercept or Release) and
// More for everything used less. The lead score and verified purchases sit
// under it for people who may see payments.

/** The web's `--ink` family for the Sunrise header, light and dark. */
private data class HeadInk(val ink: Color, val muted: Color, val line: Color, val paper: Color, val subtle: Color, val teal: Color, val amber: Color, val peach: Color)

@Composable
private fun headInk(): HeadInk = if (Neema.colors.isDark)
    HeadInk(Color(0xFFF3FAF6), Color(0xFFB2C7C2), Color(0xFF314359), Color(0xFF101B30), Color(0xFF1D2C41), Color(0xFF57E8BC), Color(0xFFFFBF60), Color(0xFF432F1D))
else HeadInk(Color(0xFF18332B), Color(0xFF536B63), Color(0xFFE4EBE6), Color.White, Color(0xFFF3F6F4), Color(0xFF007761), Color(0xFF9E4C00), Color(0xFFFFF0D6))

/** The three header buttons (Note / Intercept / Release), each in its own colour. */
internal enum class HeaderTone { Note, Intercept, Release }

internal data class HeaderControl(val label: String, val tone: HeaderTone, val busyKey: String?, val onClick: () -> Unit)

/** One line of the More menu. [changesState] lines wait while a control is in flight. */
internal data class HeaderMenuItem(
    val label: String,
    val icon: ImageVector? = null,
    val glyph: String? = null,
    val changesState: Boolean = false,
    val danger: Boolean = false,
    val onClick: () -> Unit,
)

/** The glance under the header: loading, failed (tap to retry) or read. */
internal sealed interface GlanceState {
    data object None : GlanceState
    data object Failed : GlanceState
    data class Ready(val glance: CustomerGlance) : GlanceState
}

@Composable
internal fun ThreadHeader(
    conv: Conversation,
    siblings: List<Conversation>,
    me: String?,
    convBusy: String,
    wide: Boolean,
    controls: List<HeaderControl>,
    menu: List<HeaderMenuItem>,
    locked: Boolean,
    showBack: Boolean,
    onBack: () -> Unit,
    canCall: Boolean,
    onCall: () -> Unit,
    onProfile: (() -> Unit)?,
    onSwitch: (Conversation) -> Unit,
    glance: GlanceState = GlanceState.None,
    onRetryGlance: () -> Unit = {},
    modifier: Modifier = Modifier,
) {
    val h = headInk()
    val bg = if (Neema.colors.isDark) Brush.linearGradient(listOf(Color(0xFF19283A), Color(0xFF122C2D)))
    else Brush.linearGradient(listOf(Color(0xFFFFFDF9), Color(0xFFF5FAF7)))
    BoxWithConstraints(Modifier.fillMaxWidth().background(bg).then(modifier)) {
        // A phone-width header: the identity takes the whole first line and the
        // controls sit under it on the right, beside the lead score.
        val narrow = maxWidth < 480.dp
        Column(Modifier.fillMaxWidth().padding(horizontal = if (narrow) 8.dp else 16.dp, vertical = if (narrow) 8.dp else 10.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                if (showBack) IconButton(onClick = onBack, modifier = Modifier.size(width = 36.dp, height = 44.dp)) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, "Back to inbox", tint = h.ink)
                }
                ThreadIdentity(conv, siblings, me, locked, wide, onProfile, onSwitch, h, Modifier.weight(1f))
                if (!narrow) {
                    Spacer(Modifier.width(8.dp))
                    HeaderControls(controls, menu, convBusy, canCall, onCall, h)
                }
            }
            val stats = glance as? GlanceState.Ready
            val money = stats?.let { ThreadFacts.money(it.glance) }.orEmpty()
            if (narrow) Row(Modifier.fillMaxWidth().padding(top = 2.dp), verticalAlignment = Alignment.CenterVertically) {
                stats?.glance?.leadScore?.let { LeadScore(it, h) }
                Spacer(Modifier.weight(1f))
                HeaderControls(controls, menu, convBusy, canCall, onCall, h)
            } else stats?.glance?.leadScore?.let { Row(Modifier.padding(top = 6.dp)) { LeadScore(it, h) } }
            if (glance is GlanceState.Failed) {
                Text(
                    "Customer summary unavailable · Retry", fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = h.muted,
                    modifier = Modifier.padding(top = 6.dp).clip(RoundedCornerShape(8.dp)).clickable(onClick = onRetryGlance)
                        .heightIn(min = 32.dp).wrapContentHeight().padding(horizontal = 6.dp),
                )
            }
            val orders = money.sumOf { it.orders }
            if (orders > 0 || money.isNotEmpty()) SalesStats(orders, money, h)
        }
    }
}

@Composable
private fun ThreadIdentity(
    c: Conversation, siblings: List<Conversation>, me: String?, locked: Boolean, wide: Boolean,
    onProfile: (() -> Unit)?, onSwitch: (Conversation) -> Unit, h: HeadInk, modifier: Modifier,
) {
    val phone = Fmt.formatPhone(ThreadFacts.chatNumber(c.channel, c.waId).ifEmpty { null })
    val name = if (isWebVisitor(c.waId) && c.name.isNullOrBlank()) "Website visitor" else Fmt.displayName(c.name, phone.ifEmpty { null })
    val duplicate = ThreadFacts.phoneIsName(name, phone)
    val flag = ThreadFacts.flag(c.countryIso)
    Row(modifier, verticalAlignment = Alignment.CenterVertically) {
        Box {
            Avatar(name, c.avatarUrl, size = 44.dp)
            if (flag != null) Box(
                Modifier.align(Alignment.TopEnd).offset(x = 3.dp, y = (-3).dp).size(22.dp).clip(CircleShape).background(h.paper)
                    .border(2.dp, h.paper, CircleShape)
                    .semantics { contentDescription = ThreadFacts.country(c.countryIso, null) ?: "" },
                contentAlignment = Alignment.Center,
            ) { Text(flag, fontSize = ChatType.text, lineHeight = ChatType.textLine) }
        }
        Spacer(Modifier.width(if (wide) 12.dp else 10.dp))
        Column(Modifier.weight(1f)) {
            FlowRowCompat(spacing = 8.dp) {
                Text(
                    name, fontSize = ChatType.name, lineHeight = ChatType.nameLine, fontWeight = FontWeight.SemiBold, color = h.ink,
                    maxLines = 2, overflow = TextOverflow.Ellipsis,
                    modifier = if (onProfile != null) Modifier.clip(RoundedCornerShape(4.dp))
                        .clickable(onClickLabel = "View customer profile", role = Role.Button, onClick = onProfile) else Modifier,
                )
                ThreadFacts.country(c.countryIso, c.country)?.let { Text(it, fontSize = ChatType.text, fontWeight = FontWeight.Medium, color = h.muted) }
                StageChip(ThreadFacts.stage(c), h)
            }
            FlowRowCompat(Modifier.padding(top = 2.dp), spacing = 8.dp) {
                ChannelIcons.of(c.channel)?.let { Icon(it, channelStyle(c.channel).label, tint = channelStyle(c.channel).color, modifier = Modifier.size(15.dp)) }
                    ?: Text(channelStyle(c.channel).label, fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = channelStyle(c.channel).color)
                if (phone.isNotEmpty() && !duplicate) Text(phone, style = TabularNums, fontSize = ChatType.text, fontWeight = FontWeight.Medium, color = h.ink, maxLines = 1)
                else if (isWebVisitor(c.waId)) Text("Web chat", fontSize = ChatType.text, color = h.muted)
                HandlerChip(c, me, locked, full = wide, h = h)
                // The same person on other channels: one tap switches the thread.
                if (siblings.size > 1) siblings.forEach { s ->
                    val st = channelStyle(s.channel)
                    val open = s.id == c.id
                    Text(
                        CH_SHORT[s.channel] ?: st.label, fontSize = ChatType.text, fontWeight = FontWeight.Bold,
                        color = if (open) Color.White else ink(st.color), maxLines = 1,
                        modifier = Modifier.clip(RoundedCornerShape(4.dp)).background(if (open) st.color else st.color.copy(alpha = if (Neema.colors.isDark) 0.16f else 0.08f))
                            .clickable(enabled = !open, onClickLabel = "Open the ${st.label} thread") { onSwitch(s) }.padding(horizontal = 6.dp, vertical = 2.dp),
                    )
                }
            }
        }
    }
}

/** "● Qualified" — the CRM's lead stage, its dot in the pipeline's colour. */
@Composable
private fun StageChip(stage: String, h: HeadInk) {
    val key = stage.lowercase()
    val color = if (key == "qualified" || key == "won") h.teal else h.muted
    val dot = when (key) {
        "contacted" -> Color(0xFF409BF2)
        "proposal", "negotiation" -> Color(0xFF9270F6)
        "lost" -> Color(0xFFEF5757)
        else -> color
    }
    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.semantics { contentDescription = "Lead stage: $stage" }) {
        Box(Modifier.size(6.dp).clip(CircleShape).background(dot))
        Spacer(Modifier.width(4.dp))
        Text(ThreadFacts.stageLabel(stage), fontSize = ChatType.text, fontWeight = FontWeight.Medium, color = color, maxLines = 1)
    }
}

/** Who answers: "Handled by you" (amber on peach), a colleague, Neema, Unassigned, Paused — or 🔒 when locked. */
@Composable
private fun HandlerChip(c: Conversation, me: String?, locked: Boolean, full: Boolean, h: HeadInk) {
    val hd = ThreadFacts.handling(c, me)
    val label = if (full && hd.assigned) "Handled by " + (if (hd.mine) "you" else hd.label) else hd.label
    Row(
        Modifier.then(if (hd.mine) Modifier.clip(RoundedCornerShape(7.dp)).background(h.peach).padding(horizontal = 7.dp, vertical = 2.dp) else Modifier)
            .semantics(mergeDescendants = true) {
                if (locked) contentDescription = "Locked — $label. This colleague must release or transfer the chat first"
            },
        verticalAlignment = Alignment.CenterVertically,
    ) {
        val tint = if (hd.mine) h.amber else h.muted
        when {
            locked -> Icon(Icons.Filled.Lock, "Locked", Modifier.size(13.dp), tint = tint)
            c.interceptMode == "ai" -> Icon(ChannelIcons.Sparkle, null, Modifier.size(13.dp), tint = h.teal)
            else -> Icon(Icons.Filled.Person, null, Modifier.size(13.dp), tint = tint)
        }
        Spacer(Modifier.width(4.dp))
        Text(label, fontSize = ChatType.text, fontWeight = if (hd.mine) FontWeight.Bold else FontWeight.SemiBold, color = tint, maxLines = 1)
    }
}

@Composable
private fun HeaderControls(controls: List<HeaderControl>, menu: List<HeaderMenuItem>, convBusy: String, canCall: Boolean, onCall: () -> Unit, h: HeadInk) {
    val dark = Neema.colors.isDark
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        controls.forEach { a ->
            val (bg, bd, fg) = when (a.tone) {
                HeaderTone.Note -> if (dark) Triple(Color(0xFF193D39), Color(0xFF28534B), Color(0xFFA6EEE0)) else Triple(Color(0xFFE8F3F1), Color(0xFFD0E7E2), Color(0xFF17685D))
                HeaderTone.Intercept -> if (dark) Triple(Color(0xFFFFAD27), Color(0xFFFFAD27), Color(0xFF2F1B00)) else Triple(Color(0xFFFF9B0A), Color(0xFFE99008), Color(0xFF352100))
                HeaderTone.Release -> if (dark) Triple(Color(0xFF352846), Color(0xFF543A6B), Color(0xFFE1C5FF)) else Triple(Color(0xFFF3EBFF), Color(0xFFE5D7FA), Color(0xFF7140A4))
            }
            // Exactly-once: while one control is in flight every control that changes state waits.
            val enabled = a.busyKey == null || convBusy.isEmpty()
            val busy = a.busyKey != null && convBusy == a.busyKey
            Box(
                Modifier.heightIn(min = 44.dp).alpha(if (enabled) 1f else 0.4f).clip(RoundedCornerShape(10.dp))
                    .clickable(enabled = enabled && !busy, role = Role.Button, onClick = a.onClick),
                contentAlignment = Alignment.Center,
            ) {
                Row(
                    Modifier.padding(vertical = 6.dp).height(32.dp).clip(RoundedCornerShape(8.dp)).background(bg)
                        .border(1.dp, bd, RoundedCornerShape(8.dp)).padding(horizontal = 8.dp),
                    verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    if (busy) CircularProgressIndicator(Modifier.size(12.dp), strokeWidth = 2.dp, color = fg)
                    else when (a.tone) {
                        HeaderTone.Note -> Icon(Icons.Filled.StickyNote2, null, Modifier.size(14.dp), tint = fg)
                        HeaderTone.Intercept -> Icon(Icons.Filled.PanTool, null, Modifier.size(13.dp), tint = fg)
                        HeaderTone.Release -> Text("↩", fontSize = ChatType.text, color = fg)
                    }
                    Text(a.label, fontSize = ChatType.text, fontWeight = FontWeight.Bold, color = fg, maxLines = 1)
                }
            }
        }
        if (canCall) IconButton(onClick = onCall, modifier = Modifier.size(44.dp)) {
            Icon(Icons.Filled.Call, "Call on WhatsApp", tint = ChannelColors.WhatsApp, modifier = Modifier.size(20.dp))
        }
        if (menu.isNotEmpty()) Box {
            var open by remember { mutableStateOf(false) }
            Box(
                Modifier.size(44.dp).clip(RoundedCornerShape(10.dp)).clickable(onClickLabel = "More actions", role = Role.Button) { open = true },
                contentAlignment = Alignment.Center,
            ) {
                Box(
                    Modifier.size(32.dp).clip(RoundedCornerShape(8.dp)).background(if (open) h.subtle else h.paper).border(1.dp, h.line, RoundedCornerShape(8.dp)),
                    contentAlignment = Alignment.Center,
                ) { Icon(Icons.Filled.MoreHoriz, "More actions", Modifier.size(18.dp), tint = h.ink) }
            }
            DropdownMenu(expanded = open, onDismissRequest = { open = false }, modifier = Modifier.background(h.paper).widthIn(min = 224.dp)) {
                menu.forEachIndexed { i, item ->
                    if (item.danger && i > 0) HorizontalDivider(color = h.line)
                    val fg = if (item.danger) (if (dark) Palette_red400 else Color(0xFFB42332)) else h.ink
                    DropdownMenuItem(
                        enabled = !item.changesState || convBusy.isEmpty(),
                        leadingIcon = when {
                            item.icon != null -> ({ Icon(item.icon, null, Modifier.size(16.dp), tint = fg) })
                            item.glyph != null -> ({ Text(item.glyph, fontSize = ChatType.text, color = fg) })
                            else -> null
                        },
                        text = { Text(item.label, fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = fg) },
                        onClick = { open = false; item.onClick() },
                    )
                }
            }
        }
    }
}

private val Palette_red400 = Color(0xFFF87171)

@Composable
private fun LeadScore(score: Int, h: HeadInk) {
    Row(
        Modifier.clip(RoundedCornerShape(8.dp)).background(h.teal.copy(alpha = 0.07f)).padding(horizontal = 8.dp, vertical = 4.dp)
            .semantics(mergeDescendants = true) { contentDescription = "Lead score $score out of 100" },
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text("Lead score ", fontSize = ChatType.text, color = h.muted)
        Text("$score/100", fontSize = ChatType.text, fontWeight = FontWeight.Bold, color = h.ink)
    }
}

/** "Past purchases 3 | Collected KES 12,000": verified Hub money only (crm.py _glance). */
@Composable
private fun SalesStats(orders: Int, money: List<CustomerGlance.Collected>, h: HeadInk) {
    Column(Modifier.padding(top = 8.dp)) {
        HorizontalDivider(color = h.line)
        Row(
            Modifier.fillMaxWidth().padding(top = 8.dp).height(IntrinsicSize.Min)
                .semantics(mergeDescendants = true) { contentDescription = "Sales summary" },
            verticalAlignment = Alignment.CenterVertically,
        ) {
            val cells = buildList {
                if (orders > 0) add("Past purchases" to "$orders")
                money.forEach { add("Collected" to "${it.currency} ${ThreadFacts.amount(it.amount)}") }
            }
            cells.forEachIndexed { i, (k, v) ->
                if (i > 0) VerticalDivider(color = h.line)
                Column(Modifier.weight(1f).padding(horizontal = 6.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                    Text(k, fontSize = ChatType.text, color = h.muted, maxLines = 1)
                    Text(v, fontSize = ChatType.text, fontWeight = FontWeight.Bold, color = h.ink, maxLines = 1)
                }
            }
        }
    }
}

/** The glance for the open thread, read 250 ms after it opens (quick scrolling never reads the Hub per chat). */
@Composable
internal fun rememberGlance(convId: String, allowed: Boolean, fetch: suspend (String) -> CustomerGlance?): Pair<GlanceState, () -> Unit> {
    var retry by remember(convId) { mutableIntStateOf(0) }
    var state by remember(convId, allowed) { mutableStateOf<GlanceState>(GlanceState.None) }
    LaunchedEffect(convId, allowed, retry) {
        if (!allowed) { state = GlanceState.None; return@LaunchedEffect }
        state = GlanceState.None
        kotlinx.coroutines.delay(250)
        state = try {
            fetch(convId)?.let { GlanceState.Ready(it) } ?: GlanceState.None
        } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (_: Exception) { GlanceState.Failed }
    }
    return state to { retry++ }
}
