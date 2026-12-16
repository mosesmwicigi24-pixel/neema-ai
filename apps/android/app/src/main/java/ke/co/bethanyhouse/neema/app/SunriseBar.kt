package ke.co.bethanyhouse.neema.app

import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.material3.TextButton
import androidx.compose.ui.draw.shadow
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import ke.co.bethanyhouse.neema.R
import ke.co.bethanyhouse.neema.core.ui.theme.Palette
import ke.co.bethanyhouse.neema.core.ui.theme.SunriseColors
import ke.co.bethanyhouse.neema.core.ui.theme.SunriseTheme
import ke.co.bethanyhouse.neema.core.ui.theme.WebIcons
import ke.co.bethanyhouse.neema.core.ui.theme.scaledAtMost
import ke.co.bethanyhouse.neema.feature.conversations.LivePill

/**
 * MobileNav.tsx's Sunrise header for the inbox (and its plain twin for
 * Calls): ☰, the Neema mark and name, the live count, the botanical accent,
 * then the bell and the theme switch as rounded tiles — the light and dark
 * Figma layouts (#460).
 */
@Composable
internal fun SunriseHeader(
    calls: Boolean, live: Int?, connected: Boolean, dark: Boolean, bell: Int,
    onMenu: () -> Unit, onBell: () -> Unit, onTheme: () -> Unit, onSearch: (() -> Unit)? = null,
) {
    val s = SunriseTheme.of(dark, phone = true)
    val narrow = LocalConfiguration.current.screenWidthDp <= 360
    val gap = if (narrow) 10.dp else 16.dp
    val bg: Brush = when {
        calls -> Brush.linearGradient(listOf(s.paper, s.paper))
        dark -> Brush.horizontalGradient(0f to Color(0xFF1B232F), 0.52f to Color(0xFF212A37), 1f to Color(0xFF302A27))
        else -> Brush.horizontalGradient(0f to Color(0xFFFFFEF9), 0.52f to Color(0xFFFBF7EB), 1f to Color(0xFFF5E5C9))
    }
    Column(
        Modifier.background(bg)
            .windowInsetsPadding(WindowInsets.statusBars.union(WindowInsets.displayCutout).only(WindowInsetsSides.Top + WindowInsetsSides.Horizontal)),
    ) {
        Row(
            Modifier.fillMaxWidth().height(if (calls) 54.dp else 64.dp).padding(horizontal = if (calls) 20.dp else gap),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(if (onSearch != null) 5.dp else 8.dp),
        ) {
            Tile(WebIcons.Menu, "Open navigation menu", s, framed = !calls, width = 34, onClick = onMenu)
            Image(painterResource(R.drawable.inbox_brand), null, contentScale = ContentScale.Fit, modifier = Modifier.size(32.dp).clip(RoundedCornerShape(8.dp)))
            Text(
                "Neema", fontSize = if (onSearch != null && !narrow) 20.sp else 18.sp, lineHeight = 23.sp, fontWeight = FontWeight.Bold, letterSpacing = (-0.45).sp, color = s.ink,
                maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.semantics { heading() },
            )
            if (!calls && live != null) LivePill(live, s, phone = true)
            Spacer(Modifier.weight(1f))
            if (!connected) Box(Modifier.size(8.dp).clip(RoundedCornerShape(50)).background(Palette.Amber600).semantics { contentDescription = "Reconnecting to live updates" })
            if (!calls && !narrow) Image(painterResource(R.drawable.inbox_botanical_accent), null, contentScale = ContentScale.Fit, modifier = Modifier.size(30.dp, 33.dp))
            if (onSearch != null) Tile(WebIcons.Search, "Search conversations", s, framed = true, onClick = onSearch)
            Box {
                Tile(WebIcons.Bell, if (bell > 0) "Notifications, $bell unread" else "Notifications", s, framed = !calls, onClick = onBell)
                if (bell > 0) {
                    val size = 8.sp.scaledAtMost(1.2f)
                    Box(
                        Modifier.align(Alignment.TopEnd).offset(4.dp, (-4).dp).defaultMinSize(16.dp, 16.dp)
                            .clip(RoundedCornerShape(50)).background(Palette.Red500).padding(horizontal = 4.dp),
                        contentAlignment = Alignment.Center,
                    ) { Text(if (bell > 9) "9+" else "$bell", color = Color.White, fontSize = size, lineHeight = size, fontWeight = FontWeight.SemiBold) }
                }
            }
            Tile(if (dark) WebIcons.Sun else WebIcons.Moon, if (dark) "Switch to light mode" else "Switch to dark mode", s, framed = !calls, onClick = onTheme)
        }
        if (calls) HorizontalDivider(color = s.line)
    }
}

@Composable
private fun Tile(icon: ImageVector, label: String, s: SunriseColors, framed: Boolean, width: Int = 33, onClick: () -> Unit) {
    val shape = RoundedCornerShape(11.dp)
    Box(
        Modifier.size(width.dp, width.dp).clip(shape)
            .then(if (framed) Modifier.background(if (s.dark) s.subtle else s.paper).border(1.dp, if (s.dark || width == 34) s.outline else Color.Transparent, shape) else Modifier)
            .clickable(role = Role.Button, onClickLabel = label, onClick = onClick)
            .semantics { contentDescription = label },
        contentAlignment = Alignment.Center,
    ) { Icon(icon, null, tint = s.ink, modifier = Modifier.size(18.dp)) }
}

/**
 * The workspace dock (MobileNav.tsx `inboxDock`): the active view's icon in
 * a soft amber capsule over an amber label, counts in a quiet grey pill.
 */
@Composable
internal fun SunriseDock(
    items: List<NavItem>, view: ViewId, moreActive: Boolean, dark: Boolean,
    onSelect: (ViewId) -> Unit, onMore: () -> Unit,
) {
    val s = SunriseTheme.of(dark, phone = true)
    Column(Modifier.background(if (dark) s.surfaceControls else s.paper)) {
        HorizontalDivider(color = s.line)
        Row(
            Modifier.fillMaxWidth()
                .windowInsetsPadding(WindowInsets.navigationBars.union(WindowInsets.displayCutout).only(WindowInsetsSides.Bottom + WindowInsetsSides.Horizontal))
                .padding(start = 12.dp, end = 12.dp, bottom = 11.dp)
                .selectableGroup(),
            horizontalArrangement = Arrangement.spacedBy(3.dp),
        ) {
            items.forEach { DockTab(it.icon, it.id.label, it.badge, it.id == view, s, Modifier.weight(1f)) { onSelect(it.id) } }
            DockTab(WebIcons.More, "More", 0, moreActive, s, Modifier.weight(1f), onClick = onMore)
        }
    }
}

@Composable
private fun DockTab(icon: ImageVector, label: String, badge: Int, active: Boolean, s: SunriseColors, modifier: Modifier, onClick: () -> Unit) {
    val tint = if (active) s.amber else s.mutedInk
    Box(
        modifier.heightIn(min = 58.dp)
            .selectable(selected = active, role = Role.Tab, onClick = onClick)
            .semantics(mergeDescendants = true) { contentDescription = if (badge > 0) "$label, $badge new" else label },
        contentAlignment = Alignment.Center,
    ) {
        Column(Modifier.padding(top = 7.dp, bottom = 8.dp), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(1.dp)) {
            val shape = RoundedCornerShape(20.dp)
            Box(
                Modifier.size(45.dp, 27.dp).clip(shape).background(if (active) s.accentSurface else Color.Transparent)
                    .border(1.dp, if (active && s.dark) s.accentOutline else Color.Transparent, shape),
                contentAlignment = Alignment.Center,
            ) {
                Icon(icon, null, tint = tint, modifier = Modifier.size(18.dp))
                if (badge > 0) Text(
                    if (badge > 99) "99+" else "$badge", fontSize = 10.sp, lineHeight = 11.sp, fontWeight = FontWeight.Bold, color = s.ink, maxLines = 1,
                    modifier = Modifier.align(Alignment.TopEnd).offset(6.dp, (-3).dp).clip(RoundedCornerShape(50)).background(s.subtle).padding(horizontal = 4.dp),
                )
            }
            val size = 9.sp.scaledAtMost(1.3f)
            Text(label, fontSize = size, lineHeight = 13.sp, fontWeight = if (active) FontWeight.SemiBold else FontWeight.Medium, color = tint, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
    }
}

@Composable
internal fun PhoneInboxMenu(items: List<NavItem>, dismiss: () -> Unit, account: () -> Unit, choose: (ViewId) -> Unit) {
    val s = SunriseTheme.colors()
    androidx.compose.ui.window.Dialog(
        onDismissRequest = dismiss,
        properties = androidx.compose.ui.window.DialogProperties(usePlatformDefaultWidth = false),
    ) {
        Box(Modifier.fillMaxSize().clickable(onClick = dismiss)) {
            Column(Modifier.padding(start = 16.dp, top = 62.dp, end = 16.dp).width(264.dp)
                .shadow(8.dp, RoundedCornerShape(16.dp)).clip(RoundedCornerShape(16.dp)).background(s.paper)
                .clickable(onClick = {}).padding(10.dp)
                .verticalScroll(rememberScrollState())) {
                Row(Modifier.fillMaxWidth().padding(start = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text("Menu", fontSize = 22.sp, fontWeight = FontWeight.ExtraBold, color = s.ink, modifier = Modifier.weight(1f))
                    TextButton(onClick = dismiss) { Text("Close", color = s.mutedInk) }
                }
                TextButton(onClick = account, modifier = Modifier.heightIn(min = 44.dp)) {
                    Text("Account", color = s.ink, fontSize = 14.sp)
                }
                items.forEach { item ->
                    Row(Modifier.fillMaxWidth().heightIn(min = 44.dp).clickable { choose(item.id) }.padding(horizontal = 8.dp),
                        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        Icon(item.icon, null, tint = if (item.id == ViewId.Conversations) s.amber else s.ink,
                            modifier = Modifier.width(46.dp).height(27.dp)
                                .background(if (item.id == ViewId.Conversations) s.accentSurface else Color.Transparent, RoundedCornerShape(20.dp))
                                .padding(5.dp))
                        Text(item.id.label, fontSize = 14.sp, color = s.ink, modifier = Modifier.weight(1f))
                        if (item.badge > 0) Text(item.badge.toString(), fontSize = 10.sp, color = s.mutedInk)
                    }
                }
            }
        }
    }
}
