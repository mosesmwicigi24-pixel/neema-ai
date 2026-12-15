package ke.co.bethanyhouse.neema.feature.conversations

import androidx.compose.animation.animateContentSize
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowForward
import androidx.compose.material.icons.automirrored.filled.OpenInNew
import androidx.compose.material.icons.filled.Description
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material.icons.filled.Inventory2
import androidx.compose.material.icons.automirrored.filled.ReceiptLong
import androidx.compose.material.icons.filled.AccountBalanceWallet
import androidx.compose.material.icons.filled.WarningAmber
import androidx.compose.material.icons.outlined.ChatBubbleOutline
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import ke.co.bethanyhouse.neema.core.ui.theme.Neema
import ke.co.bethanyhouse.neema.core.ui.theme.Palette
import ke.co.bethanyhouse.neema.core.util.Fmt

// What the thread draws for a message that is more than words: a non-plain
// kind (components/ui/MessageKindCard.tsx), a WhatsApp template summary
// (views/TemplateBubble.tsx), an outreach tag, and a Facebook comment's
// private Messenger reply (views/PrivateCommentReply.tsx). The words come from
// MessageKinds / ThreadFacts; these only draw.

private data class ToneLook(val ink: Color, val soft: Color, val border: Color)

private fun toneLook(t: KindTone): ToneLook = when (t) {
    KindTone.Neutral -> ToneLook(Color(0xFF1C2917), Color(0xFFF5F7F2), Color(0xFFE2E8E0))
    KindTone.Info -> ToneLook(Color(0xFF1C2917), Color(0xFFF2F7EE), Color(0xFFD7ECD9))
    KindTone.Good -> ToneLook(Color(0xFF128C4B), Color(0xFFE7F6EC), Color(0xFFB7E4C7))
    KindTone.Warn -> ToneLook(Color(0xFFA15C00), Color(0xFFFFF6E5), Color(0xFFF3D9A4))
    KindTone.Muted -> ToneLook(Color(0xFF57534E), Color(0xFFF5F5F4), Color(0xFFE7E5E4))
}

/** Inside the bubble: icon + title, lines, an optional link, Meta's small print. */
@Composable
internal fun MessageKindCard(view: KindView, inbound: Boolean) {
    val dark = Neema.colors.isDark
    val t = toneLook(view.tone)
    val titleInk = if (!inbound) LocalContentColor.current else if (dark) ink(t.ink) else t.ink
    val lineInk = if (!inbound) LocalContentColor.current.copy(alpha = 0.85f) else if (dark) Neema.colors.textMid else Palette.Stone600
    val uri = LocalUriHandler.current
    Column(Modifier.widthIn(min = 180.dp, max = 320.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(verticalAlignment = Alignment.Top) {
            Text(view.icon, fontSize = 14.sp, lineHeight = 18.sp, modifier = Modifier.clearAndSetSemantics { })
            Spacer(Modifier.width(8.dp))
            Text(view.title, fontSize = ChatType.text, lineHeight = ChatType.textLine, fontWeight = FontWeight.SemiBold, color = titleInk)
        }
        view.lines.forEach { l -> Text(l, fontSize = ChatType.text, lineHeight = ChatType.textLine, color = lineInk, modifier = Modifier.padding(start = 28.dp)) }
        view.link?.let { link ->
            Row(
                Modifier.padding(start = 28.dp).height(32.dp).clip(RoundedCornerShape(50)).background(Color.White)
                    .border(1.dp, Color(0xFFB7E4C7), RoundedCornerShape(50))
                    .clickable(onClickLabel = link.label) { runCatching { uri.openUri(link.href) } }.padding(horizontal = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(link.label, fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = Color(0xFF128C4B))
                Spacer(Modifier.width(4.dp))
                Text("↗", fontSize = ChatType.text, color = Color(0xFF128C4B))
            }
        }
        view.details?.let { Text(it, fontSize = ChatType.text, lineHeight = ChatType.textLine, color = if (dark) Neema.colors.muted else Color(0xFF78716C), modifier = Modifier.padding(start = 28.dp)) }
    }
}

/** A centred event line (a number change, a call-permission tap, a photo album notice). */
@Composable
internal fun MessageKindPill(view: KindView, at: String?) {
    val dark = Neema.colors.isDark
    val t = toneLook(view.tone)
    val look = tint(t.soft, t.ink, t.border)
    val rule = if (dark) Neema.colors.border else Palette.Stone200
    val sub = if (dark) Neema.colors.muted else Palette.Stone600
    Row(Modifier.fillMaxWidth().padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
        HorizontalDivider(Modifier.weight(1f), color = rule)
        FlowRowCompat(
            Modifier.padding(horizontal = 8.dp).widthIn(max = 340.dp).clip(RoundedCornerShape(50)).background(look.bg)
                .border(1.dp, look.border, RoundedCornerShape(50)).padding(horizontal = 12.dp, vertical = 4.dp),
            spacing = 6.dp,
        ) {
            Text(view.icon, fontSize = ChatType.text)
            Text(view.title, fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = look.fg)
            view.lines.forEach { Text("· $it", fontSize = ChatType.text, color = sub) }
            at?.let { Fmt.millis(it) }?.let { ms ->
                val clock = java.text.SimpleDateFormat("HH:mm", java.util.Locale.getDefault()).format(java.util.Date(ms))
                Text("· $clock", fontSize = ChatType.text, color = sub)
            }
        }
        HorizontalDivider(Modifier.weight(1f), color = rule)
    }
}

/** The delivery tag colour under an outbound text: amber/slate on Neema's dark bubble, ink on ours. */
internal fun badgeInk(ai: Boolean, warn: Boolean): Color =
    if (ai) (if (warn) Color(0xFFFCD34D) else Color(0xFFCBD5E1)) else Color(0xFF0A2E05)

/** "follow-up · read" under an unprompted outbound text. */
@Composable
internal fun OutreachLine(badge: OutreachBadge, ai: Boolean) {
    Text(
        badge.label + (badge.detail?.let { " · $it" } ?: ""), fontSize = ChatType.text, lineHeight = ChatType.textLine,
        color = badgeInk(ai, badge.warn), modifier = Modifier.padding(top = 4.dp),
    )
}

/** A WhatsApp template sent from its slots: the order, the update, a receipt link, the saved details. */
@Composable
internal fun TemplateBubble(summary: TemplateSummary, badge: OutreachBadge?, ai: Boolean) {
    val fg = LocalContentColor.current
    val uri = LocalUriHandler.current
    val lines = MessageKinds.paymentUpdateLines(summary.status)
    var open by rememberSaveable { mutableStateOf(false) }
    Column(Modifier.widthIn(max = 360.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Icon(Icons.Filled.Description, null, Modifier.size(15.dp), tint = fg)
            Spacer(Modifier.width(8.dp))
            Text("Template summary" + (summary.recipient?.let { " · $it" } ?: ""), fontSize = ChatType.text, fontWeight = FontWeight.SemiBold,
                modifier = Modifier.semantics { heading() })
        }
        summary.order?.let { Text(it, fontSize = ChatType.text, fontWeight = FontWeight.Medium, modifier = Modifier.padding(start = 23.dp)) }
        if (lines != null) {
            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Row(verticalAlignment = Alignment.Top) {
                    Icon(Icons.Filled.AccountBalanceWallet, null, Modifier.padding(top = 2.dp).size(15.dp), tint = fg.copy(alpha = 0.8f))
                    Spacer(Modifier.width(8.dp)); Text(lines[0], fontSize = ChatType.text, lineHeight = ChatType.textLine)
                }
                Row(verticalAlignment = Alignment.Top) {
                    Icon(Icons.Filled.Inventory2, null, Modifier.padding(top = 2.dp).size(15.dp), tint = fg.copy(alpha = 0.8f))
                    Spacer(Modifier.width(8.dp)); Text(lines[1] + ".", fontSize = ChatType.text, lineHeight = ChatType.textLine)
                }
            }
        } else summary.status?.let { Text(it, fontSize = ChatType.text, lineHeight = ChatType.textLine) }
        summary.receipt?.let { href ->
            Row(
                Modifier.fillMaxWidth().heightIn(min = 40.dp).clip(RoundedCornerShape(8.dp)).background(Color.White.copy(alpha = 0.1f))
                    .border(1.dp, fg.copy(alpha = 0.3f), RoundedCornerShape(8.dp))
                    .clickable(onClickLabel = "View receipt") { runCatching { uri.openUri(href) } }.padding(horizontal = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Icon(Icons.AutoMirrored.Filled.ReceiptLong, null, Modifier.size(15.dp), tint = fg)
                Spacer(Modifier.width(8.dp))
                Text("View receipt", fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
                Icon(Icons.AutoMirrored.Filled.OpenInNew, null, Modifier.size(14.dp), tint = fg)
            }
        }
        HorizontalDivider(color = fg.copy(alpha = 0.2f))
        Column(Modifier.animateContentSize()) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Row(
                    Modifier.weight(1f, fill = false).heightIn(min = 32.dp).clip(RoundedCornerShape(4.dp))
                        .clickable(onClickLabel = if (open) "Hide saved details" else "Show saved details") { open = !open },
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("Saved details", fontSize = ChatType.text)
                    Icon(Icons.Filled.ExpandMore, null, Modifier.size(14.dp).rotate(if (open) 180f else 0f), tint = fg)
                }
                Spacer(Modifier.weight(1f))
                badge?.let { b ->
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        if (b.warn) { Icon(Icons.Filled.WarningAmber, null, Modifier.size(13.dp), tint = badgeInk(ai, true)); Spacer(Modifier.width(4.dp)) }
                        if (b.label.isNotEmpty()) Text(b.label.replaceFirstChar { it.uppercaseChar() }, fontSize = ChatType.text, color = badgeInk(ai, b.warn))
                    }
                }
            }
            badge?.detail?.let { Text(it, fontSize = ChatType.text, textAlign = TextAlign.End, modifier = Modifier.fillMaxWidth()) }
            if (open) Column(Modifier.padding(vertical = 4.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                DetailRow("Template", summary.template)
                DetailRow("First name", summary.name)
                summary.fieldOrder?.let { DetailRow("Order", it) }
            }
        }
    }
}

@Composable
private fun DetailRow(k: String, v: String) {
    Row {
        Text(k, fontSize = ChatType.text, lineHeight = ChatType.textLine, modifier = Modifier.width(76.dp), color = LocalContentColor.current.copy(alpha = 0.8f))
        Text(v, fontSize = ChatType.text, lineHeight = ChatType.textLine)
    }
}

/** A Facebook comment's private Messenger reply and its staff follow-up links. */
@Composable
internal fun PrivateCommentReplyCard(reply: PrivateReply, onOpenThread: (String) -> Unit) {
    val dark = Neema.colors.isDark
    val bg = if (dark) Neema.colors.bg3 else Palette.Slate50
    val border = if (dark) Neema.colors.border else Color(0xFFCBD5E1)
    val text = if (dark) Neema.colors.text else Color(0xFF0F172A)
    val muted = if (dark) Neema.colors.muted else Palette.Slate600
    val tint = if (dark) Palette.Blue300 else Palette.Blue800
    val statusColor = when (reply.status) {
        "accepted" -> if (dark) Palette.Emerald200 else Palette.Emerald700
        "failed" -> if (dark) Palette.Red300 else Palette.Red700
        else -> muted
    }
    val uri = LocalUriHandler.current
    val thread = reply.messengerConversationId.takeIf { reply.status == "accepted" }
    val external = (reply.threadUrl ?: reply.pageInboxUrl).takeIf { reply.status == "accepted" }
    val shape = RoundedCornerShape(12.dp)
    var open by rememberSaveable(reply.commentId) { mutableStateOf(false) }
    Column(
        Modifier.padding(top = 8.dp).fillMaxWidth().clip(shape).background(bg).border(1.dp, border, shape)
            .padding(8.dp).animateContentSize(),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Row(
            Modifier.fillMaxWidth().heightIn(min = 44.dp).clickable(
                role = Role.Button, onClickLabel = if (open) "Hide private reply" else "Show private reply",
            ) { open = !open },
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(
                Modifier.size(28.dp).background(tint.copy(alpha = 0.10f), RoundedCornerShape(8.dp)),
                contentAlignment = Alignment.Center,
            ) { Icon(Icons.Outlined.ChatBubbleOutline, null, Modifier.size(15.dp), tint = tint) }
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text("Private Messenger reply", fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = text)
                Text(reply.statusLabel, fontSize = ChatType.text, fontWeight = FontWeight.Medium, color = statusColor)
            }
            Icon(Icons.Filled.ExpandMore, null, Modifier.size(18.dp).rotate(if (open) 180f else 0f), tint = muted)
        }

        if (thread != null || external != null) {
            FlowRowCompat(spacing = 2.dp) {
                if (thread != null) PrivateReplyAction(
                    label = "Messenger", description = "Open Messenger thread", tint = tint,
                    primary = true, opensExternally = false, onClick = { onOpenThread(thread) },
                )
                if (external != null) PrivateReplyAction(
                    label = if (reply.threadUrl != null) "Meta thread" else "Meta inbox",
                    description = if (reply.threadUrl != null) "Open in Meta Business Suite" else "Open Page inbox in Meta",
                    tint = tint, primary = thread == null, opensExternally = true,
                    onClick = { runCatching { uri.openUri(external) } },
                )
            }
        }

        if (open) {
            HorizontalDivider(color = border)
            Text(reply.text, fontSize = ChatType.text, lineHeight = ChatType.textLine, color = text)
            reply.translation?.let { tr ->
                HorizontalDivider(color = border)
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text("English translation", fontSize = ChatType.text, fontWeight = FontWeight.Medium, color = muted)
                    Text(tr, fontSize = ChatType.text, lineHeight = ChatType.textLine, color = text)
                }
            }
        }
    }
}

@Composable
private fun PrivateReplyAction(
    label: String,
    description: String,
    tint: Color,
    primary: Boolean,
    opensExternally: Boolean,
    onClick: () -> Unit,
) {
    TextButton(
        onClick = onClick,
        modifier = Modifier.semantics { contentDescription = description },
        shape = RoundedCornerShape(8.dp),
        colors = ButtonDefaults.textButtonColors(
            containerColor = if (primary) tint.copy(alpha = 0.12f) else Color.Transparent,
            contentColor = tint,
        ),
        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
    ) {
        Text(label, fontSize = ChatType.text, fontWeight = FontWeight.SemiBold)
        Spacer(Modifier.width(5.dp))
        Icon(
            if (opensExternally) Icons.AutoMirrored.Filled.OpenInNew else Icons.AutoMirrored.Filled.ArrowForward,
            contentDescription = null, modifier = Modifier.size(12.dp),
        )
    }
}
