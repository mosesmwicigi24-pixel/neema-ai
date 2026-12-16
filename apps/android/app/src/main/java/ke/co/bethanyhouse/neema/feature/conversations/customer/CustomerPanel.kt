@file:OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)

package ke.co.bethanyhouse.neema.feature.conversations.customer

import ke.co.bethanyhouse.neema.feature.conversations.ChatType

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material.icons.filled.Call
import androidx.compose.material.icons.outlined.ChatBubbleOutline
import androidx.compose.material.icons.outlined.Person
import androidx.compose.material3.*
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalUriHandler
import ke.co.bethanyhouse.neema.core.ui.theme.NeemaMono
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.viewmodel.compose.viewModel
import coil.compose.AsyncImage
import ke.co.bethanyhouse.neema.app.DashboardViewModel
import ke.co.bethanyhouse.neema.core.model.Conversation
import ke.co.bethanyhouse.neema.core.model.Order
import ke.co.bethanyhouse.neema.core.ui.components.Avatar
import ke.co.bethanyhouse.neema.core.ui.components.Loading
import ke.co.bethanyhouse.neema.core.ui.theme.Neema
import ke.co.bethanyhouse.neema.feature.conversations.webHeight
import ke.co.bethanyhouse.neema.core.util.Fmt
import ke.co.bethanyhouse.neema.feature.conversations.isWebVisitor
import kotlin.math.roundToInt
import ke.co.bethanyhouse.neema.core.ui.theme.Palette

/**
 * The customer profile / CRM panel beside a thread (components/ui/CustomerSidebar.tsx).
 *
 * CONTRACT — the inbox calls exactly this signature:
 *  - [conversation]: the open thread's row
 *  - [onClose]: hide the panel
 *  - [onOpenIdentity]: jump to this person's thread on another channel
 *  - [onNameChange]: the agent renamed the customer; the inbox patches its rows
 *  - [hideHeader]: the phone layout shows its own sheet header
 * Orders come from dash.orders; toasts go through dash.toast().
 *
 * The panel scrolls on its own; the made-to-order card stays pinned under the
 * scroll, as on the web (Quick Actions left the panel in #459). It fills whatever [modifier] gives
 * it — a ~320dp side pane on tablets, a sheet or page on phones.
 */
@Composable
fun CustomerPanel(
    dash: DashboardViewModel,
    conversation: Conversation,
    onClose: () -> Unit,
    onOpenIdentity: (channel: String, externalId: String) -> Unit,
    onNameChange: (waId: String, newName: String) -> Unit,
    modifier: Modifier = Modifier,
    hideHeader: Boolean = false,
    workspaceTab: CustomerTab? = null,
    onTabChange: ((CustomerTab) -> Unit)? = null,
    onOpenChat: ((String, String?, String?) -> Unit)? = null,
    ledger: JourneyViewModel.Ledger? = null,
    retryActivity: () -> Unit = {},
) {
    val c = Neema.colors
    val me by dash.me.collectAsState()
    val agents by dash.agents.collectAsState()
    val session by dash.session.collectAsState()
    // Web parity (owner's call): CustomerSidebar is open to every signed-in
    // agent and the CRM routes only check login. Only the stage editor stays
    // admin-only — shown exactly to whom PUT /settings/pipeline-stages admits
    // (superuser or the admin role), so nobody gets an editor that 403s.
    val isAdmin = remember(me, agents, session) { canEditPipelineStages(dash) }
    // Orders, money and Hub history only for a viewer who may see conversations AND orders (#441).
    val access by dash.access.collectAsState()
    val canSeeOrders = access.can(ke.co.bethanyhouse.neema.core.perm.Perms.VIEW_CONVERSATIONS) &&
        access.can(ke.co.bethanyhouse.neema.core.perm.Perms.VIEW_ORDERS)

    Column(modifier.fillMaxSize().background(c.bg2)) {
        if (!hideHeader) PanelHeader(onClose, workspaceTab != null)
        val vm: CustomerViewModel = viewModel(key = "customer:${conversation.id}") { CustomerViewModel(dash, conversation) }
        // The web reloads the profile when the thread's row changes (new message, rename).
        LaunchedEffect(vm, conversation) { vm.sync(conversation) }
        // Live only while on screen: re-shown → refetch; foreground / reconnect / orders → catch up.
        DisposableEffect(vm) {
            vm.onShown()
            onDispose { vm.onHidden() }
        }
        if (workspaceTab != null && onTabChange != null) {
            val profile by vm.profile.collectAsState()
            Text(profile?.name ?: conversation.name ?: "Contact", fontSize = ChatType.name,
                fontWeight = FontWeight.Bold, color = c.text,
                modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 10.dp))
            ledger?.events?.firstOrNull { it.kind != "flag" && it.level != "technical" }?.let { last ->
                Row(Modifier.fillMaxWidth().background(Sunrise.subtle).clickable { onTabChange(CustomerTab.Activity) }
                    .padding(horizontal = 16.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text("Latest activity", fontSize = ChatType.text, fontWeight = FontWeight.Bold, color = Sunrise.teal)
                        Text(last.label, fontSize = ChatType.text, color = Sunrise.teal, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    }
                    last.at?.let { Text(Fmt.timeAgo(it), fontSize = ChatType.text, color = Sunrise.teal) }
                }
            }
            Tabs(workspaceTab, activity = true, onSelect = onTabChange)
        }
        if (workspaceTab == CustomerTab.Activity && onOpenChat != null && onTabChange != null) {
            CustomerJourney(dash, conversation, ledger, retryActivity, onClose = { onTabChange(CustomerTab.Profile) }, onOpenChat = onOpenChat,
                modifier = Modifier.weight(1f).fillMaxWidth(), closeLabel = "Close activity")
        } else PanelBody(
            vm = vm, dash = dash, conversation = conversation,
            canEdit = true,
            canReply = true,
            canProduce = true,
            isAdmin = isAdmin,
            canSeeOrders = canSeeOrders,
            onOpenIdentity = onOpenIdentity,
            onNameChange = onNameChange, workspaceTab = workspaceTab, ledger = ledger, onOpenChat = onOpenChat,
        )
    }
}

/**
 * The server's rule for PUT /admin/settings/pipeline-stages (crm.py): superuser
 * or role admin — read from the freshest record of this agent (the polled team
 * row, else /admin/me; hidden until one has loaded), so a demoted admin loses
 * the editor on the next poll or 403 refetch.
 *
 * A deliberate exception to "gate only where the web gates": the web shows the
 * editor to everyone and the server refuses all but these agents, so hiding it
 * removes nothing anyone could actually do.
 */
internal fun canEditPipelineStages(dash: DashboardViewModel): Boolean {
    val a = dash.currentAgent ?: return false
    return a.isSuperuser || a.role == "admin"
}

/** The docked panel heading and collapse control. */
@Composable
private fun PanelHeader(onClose: () -> Unit, workspace: Boolean) {
    val c = Neema.colors
    Row(Modifier.fillMaxWidth().padding(start = 16.dp, end = 4.dp).height(48.dp), verticalAlignment = Alignment.CenterVertically) {
        Icon(Icons.Outlined.Person, null, tint = Sunrise.ink, modifier = Modifier.size(16.dp))
        Spacer(Modifier.width(6.dp))
        Text(if (workspace) "Contact workspace" else "Profile", fontSize = ChatType.name, fontWeight = FontWeight.Bold, color = Sunrise.ink, modifier = Modifier.weight(1f))
        IconButton(onClick = onClose) {
            Icon(Icons.AutoMirrored.Filled.KeyboardArrowRight, "Collapse sidebar", tint = c.muted)
        }
    }
    HorizontalDivider(color = c.hairline)
}

/** Order → the panel's order shape (the fallback when the profile carries no hub history). */
private fun Order.toPanel() = PanelOrder(
    id = id, orderNumber = hubOrderNumber, status = status, paymentStatus = paymentStatus,
    total = total, subtotal = subtotal, currencyCode = currency, createdAt = createdAt,
    items = items.map { PanelOrderItem(name = it.name, qty = it.qty, total = it.total) }, source = "whatsapp",
)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun ColumnScope.PanelBody(
    vm: CustomerViewModel,
    dash: DashboardViewModel,
    conversation: Conversation,
    canEdit: Boolean,
    canReply: Boolean,
    canProduce: Boolean,
    isAdmin: Boolean,
    canSeeOrders: Boolean,
    onOpenIdentity: (String, String) -> Unit,
    onNameChange: (String, String) -> Unit,
    workspaceTab: CustomerTab?,
    ledger: JourneyViewModel.Ledger?,
    onOpenChat: ((String, String?, String?) -> Unit)?,
) {
    val c = Neema.colors
    val loading by vm.loading.collectAsState()
    val refreshing by vm.refreshing.collectAsState()
    val profile by vm.profile.collectAsState()
    val saving by vm.saving.collectAsState()
    val storedTab by vm.tab.collectAsState()
    val tab = workspaceTab ?: storedTab
    val customStages by vm.customStages.collectAsState()
    val allOrders by dash.orders.collectAsState()

    if (loading && profile == null) { Loading(Modifier.weight(1f)); return }
    val p = profile ?: return

    // Prefer the hub history served on the profile (POS, web AND WhatsApp); fall
    // back to the local WhatsApp orders only when the profile has none.
    val showOrders = showOrders(canSeeOrders, p)
    val orders = remember(p.orders, allOrders, conversation.waId, showOrders) {
        if (!showOrders) emptyList()
        else p.orders ?: allOrders.filter { it.waId == conversation.waId || it.contactPhone == conversation.waId }.map { it.toPanel() }
    }
    // Lifetime spend is the hub's; the client sum is only a fallback.
    val totalSpent = p.totalSpent.takeIf { it != 0.0 } ?: orders.sumOf { it.amount }
    val lastOrder = orders.maxByOrNull { Fmt.millis(it.createdIso) ?: 0L }
    val ctx = PanelCtx(p, orders, totalSpent, lastOrder, customStages, canEdit, canReply, isAdmin, showOrders)

    // The web pins the made-to-order card under the scroll. On a
    // short pane (a landscape tablet, a small sheet) that pair would leave almost no
    // room to scroll, so there the card rides at the top of the scroll instead.
    BoxWithConstraints(Modifier.weight(1f).fillMaxWidth()) {
        val pinEnquiry = maxHeight >= PIN_ENQUIRY_MIN_HEIGHT
        Column(Modifier.fillMaxSize()) {
            PullToRefreshBox(isRefreshing = refreshing, onRefresh = { vm.refresh() }, modifier = Modifier.weight(1f)) {
                // The tab body's surface runs to the bottom even when a tab is short, as on the web.
                Column(Modifier.fillMaxSize().background(c.surface).verticalScroll(rememberScrollState())) {
                    LoadErrorBanner(vm, refreshing)
                    Hero(vm, ctx, saving, conversation, onOpenIdentity)
                    HorizontalDivider(color = c.hairline)
                    if (vm.callsKey() != null) {
                        CallsSection(vm, dash)
                        HorizontalDivider(color = c.hairline)
                    }
                    QuickStats(ctx)
                    HorizontalDivider(color = c.hairline)
                    if (!pinEnquiry) EnquiryCard(vm, canProduce, inline = true)
                    if (workspaceTab == null) Tabs(tab, activity = false) { vm.tab.value = it }
                    Column(Modifier.fillMaxWidth().background(c.surface).padding(16.dp)) {
                        when (tab) {
                            CustomerTab.Profile, CustomerTab.Activity -> ProfileTab(vm, ctx, onNameChange, onOpenIdentity)
                            CustomerTab.Insights -> {
                                ledger?.hold?.takeIf { it.isActive() }?.let { WorkspaceWaitingCard(it) }
                                if (showOrders && onOpenChat != null) ledger?.quote?.let { quote ->
                                    Column(Modifier.fillMaxWidth().padding(vertical = 10.dp).background(Sunrise.subtle).padding(12.dp)) {
                                        Text("Latest verified quote", fontSize = ChatType.name, fontWeight = FontWeight.Bold)
                                        quote.lines.forEach { line ->
                                            Row(Modifier.fillMaxWidth().padding(top = 5.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                                Text(line.name, fontSize = ChatType.text, modifier = Modifier.weight(1f))
                                                Text("${line.currency} ${line.price}", fontSize = ChatType.text)
                                            }
                                        }
                                        TextButton(onClick = { onOpenChat(conversation.id, quote.at, quote.messageId) }) {
                                            Text("View quoted message", color = Sunrise.teal)
                                        }
                                    }
                                }
                                InsightsTab(ctx)
                            }
                        }
                    }
                }
            }
            if (pinEnquiry) EnquiryCard(vm, canProduce, inline = false)
        }
    }
}

/**
 * The last profile GET failed: say why above what is still shown (the last good
 * profile, or the fallback from the chat row), with a Retry. The web shows the
 * fallback silently, so an agent offline in a matatu could not tell it apart
 * from a customer with no history.
 */
@Composable
private fun LoadErrorBanner(vm: CustomerViewModel, refreshing: Boolean) {
    val error by vm.loadError.collectAsState()
    val msg = error ?: return
    val c = Neema.colors
    val amber = if (c.isDark) Palette.Amber300 else Palette.Amber800
    Row(
        Modifier.fillMaxWidth().background(if (c.isDark) Palette.Amber500.copy(alpha = 0.12f) else Palette.Amber50)
            .padding(start = 16.dp, end = 8.dp, top = 8.dp, bottom = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(msg, fontSize = ChatType.text, lineHeight = ChatType.textLine, color = amber, modifier = Modifier.weight(1f))
        Spacer(Modifier.width(8.dp))
        TextButton(onClick = { vm.refresh() }, enabled = !refreshing, contentPadding = PaddingValues(horizontal = 10.dp)) {
            Text(if (refreshing) "Retrying…" else "Retry", fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = amber)
        }
    }
    HorizontalDivider(color = if (c.isDark) Palette.Amber500.copy(alpha = 0.3f) else Palette.Amber300)
}

/** Below this the made-to-order card scrolls with the panel instead of being pinned. */
private val PIN_ENQUIRY_MIN_HEIGHT = 860.dp

// ── Hero ────────────────────────────────────────────────────────────────────

@Composable
private fun Hero(
    vm: CustomerViewModel,
    ctx: PanelCtx,
    saving: Boolean,
    conversation: Conversation,
    onOpenIdentity: (String, String) -> Unit,
) {
    val p = ctx.profile
    val c = Neema.colors
    val uri = LocalUriHandler.current
    val templateBusy by vm.templateBusy.collectAsState()
    val inviteBusy by vm.inviteBusy.collectAsState()
    val callBusy by vm.callBusy.collectAsState()
    val callChannels by vm.callChannels.collectAsState()
    // A dialable phone — never a web visitor's `web_<hash>` key (see realPhoneDigits).
    val phoneDigits = realPhoneDigits(p.phone)
    // A website chat visitor with no phone on file: say so, never a number made from the hash.
    val webVisitor = isWebVisitor(p.waId) && phoneDigits == null

    Column(Modifier.fillMaxWidth().background(c.bg2).padding(start = 16.dp, end = 16.dp, top = 16.dp, bottom = 12.dp)) {
        Row(verticalAlignment = Alignment.Top) {
            Avatar(Fmt.displayName(p.name, p.waId), size = 44.dp)
            Spacer(Modifier.width(12.dp))
            Column(Modifier.weight(1f)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    if (!p.name.isNullOrEmpty()) {
                        Text(p.name, fontSize = ChatType.name, fontWeight = FontWeight.Bold, color = c.text, maxLines = 1,
                            overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f, fill = false))
                    } else {
                        // The thread header's words for an unnamed web visitor; otherwise the web's "Unknown".
                        Text(if (isWebVisitor(p.waId)) "Website visitor" else "Unknown", fontSize = ChatType.text, fontStyle = FontStyle.Italic, color = c.muted)
                    }
                    if (p.nameConfirmed) Text(" ✓", fontSize = ChatType.text, fontWeight = FontWeight.Bold, color = Palette.Emerald600)
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    val flag = Fmt.flagEmoji(p.countryIso)
                    if (flag.isNotEmpty()) Text("$flag ", fontSize = ChatType.text)
                    // The web: the phone when it has ≥ 7 digits, else the wa_id.
                    val phoneLike = (p.phone ?: "").count { it.isDigit() } >= 7 && !isWebVisitor(p.phone)
                    // A Messenger call's details (Calls view): the PSID standing in for the key is no number — never shown.
                    val appId = conversation.id.startsWith("call:") && conversation.channel == "messenger" &&
                        !conversation.externalId.isNullOrEmpty() && p.waId?.filter { it.isDigit() } == conversation.externalId?.filter { it.isDigit() }
                    if (webVisitor || phoneLike || !appId) Text(
                        if (webVisitor) "Web chat" else Fmt.formatPhone(if (phoneLike) p.phone else p.waId),
                        fontSize = ChatType.text, color = c.muted, fontFamily = if (webVisitor) null else NeemaMono,
                        maxLines = 1, overflow = TextOverflow.Ellipsis,
                    )
                }
                FlowRow(
                    Modifier.padding(top = 6.dp),
                    horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    val sm = stageMeta(ctx.stage)
                    Row(
                        Modifier.clip(RoundedCornerShape(50)).background(sm.color.dim()).padding(horizontal = 6.dp, vertical = 2.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Box(Modifier.size(6.dp).clip(RoundedCornerShape(50)).background(sm.dot))
                        Spacer(Modifier.width(4.dp))
                        Text(sm.label, fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = sm.color.themed())
                    }
                    p.countryIso?.takeIf { it.isNotEmpty() }?.let { iso ->
                        Hint(p.country ?: iso) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                // Coil renders PNG, not the SVG flag_url may point at.
                                val flagUrl = p.flagUrl?.takeUnless { it.endsWith(".svg") }
                                    ?: "https://flagcdn.com/w40/${iso.lowercase()}.png"
                                AsyncImage(flagUrl, iso, contentScale = ContentScale.Crop,
                                    modifier = Modifier.size(16.dp).clip(RoundedCornerShape(2.dp)).border(1.dp, c.hairline, RoundedCornerShape(2.dp)))
                                Spacer(Modifier.width(4.dp))
                                // An explicit (user-entered) country wins over the ISO's English name.
                                Text(p.country?.trim()?.ifEmpty { null } ?: Fmt.countryName(iso), fontSize = ChatType.text, color = c.textMid)
                            }
                        }
                    }
                    if (saving) Text("saving…", fontSize = ChatType.text, color = c.muted)
                }
            }
        }

        // The SERVER owns the score (it ranks the leads list on it).
        val score = minOf(100, p.leadScore.roundToInt())
        Row(Modifier.fillMaxWidth().padding(top = 12.dp, bottom = 4.dp)) {
            Text("Lead Score", fontSize = ChatType.text, fontWeight = FontWeight.Medium, color = c.muted, modifier = Modifier.weight(1f))
            Text("$score/100", fontSize = ChatType.text, color = c.textMid)
        }
        ScoreBar(score)

        // Segment badge + buying rhythm — a quick read while chatting.
        p.tier?.takeIf { it.isNotEmpty() }?.let { tier ->
            val tm = TIER_META[tier]
            FlowRow(Modifier.padding(top = 8.dp), horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(4.dp),
                itemVerticalAlignment = Alignment.CenterVertically) {
                Hint(tm?.title) {
                    val fg = tm?.color?.themed() ?: c.textMid
                    Text(
                        p.tierLabel?.ifEmpty { null } ?: tm?.label ?: tier, fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = fg,
                        modifier = Modifier.clip(RoundedCornerShape(4.dp)).background(if (c.isDark || tm == null) fg.dim(0.1f) else tm.bg)
                            .border(1.dp, tm?.border ?: c.hairline, RoundedCornerShape(4.dp)).padding(horizontal = 6.dp, vertical = 2.dp),
                    )
                }
                p.buyingRhythm?.cadenceLabel?.takeIf { it.isNotEmpty() }?.let { Text("Buys $it", fontSize = ChatType.text, color = c.textMid) }
                if (p.buyingRhythm?.overdue == true) {
                    Hint("Past their usual buying gap — a good moment to reach out") {
                        Text(
                            "⏰ Overdue", fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = Palette.Amber700.themed(),
                            modifier = Modifier.clip(RoundedCornerShape(4.dp))
                                .background(if (c.isDark) Palette.Amber500.dim(0.1f) else Palette.Amber50)
                                .border(1.dp, Palette.Amber300, RoundedCornerShape(4.dp)).padding(horizontal = 6.dp, vertical = 2.dp),
                        )
                    }
                }
            }
        }

        // Channel chips (tap → that channel's thread), the WhatsApp invite, "+N merged".
        FlowRow(Modifier.padding(top = 8.dp), horizontalArrangement = Arrangement.spacedBy(4.dp), verticalArrangement = Arrangement.spacedBy(4.dp),
            itemVerticalAlignment = Alignment.CenterVertically) {
            p.channels.forEach { ch ->
                val label = channelLabel(ch.channel, ch.identifier)
                Hint("Open $label conversation") {
                    Row(
                        Modifier.clip(RoundedCornerShape(4.dp)).background(if (c.isDark) c.bg3 else Palette.Slate100).border(1.dp, c.border, RoundedCornerShape(4.dp))
                            .clickable {
                                // Non-WhatsApp channels have no wa_id identifier; this thread's own handle stands in.
                                val handle = ch.identifier ?: if (ch.channel == conversation.channel) conversation.handle else ""
                                onOpenIdentity(ch.channel, handle)
                            }
                            .padding(horizontal = 6.dp, vertical = 2.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        ChannelBadge(badgeKey(ch.channel, ch.identifier), 20.dp)
                        Spacer(Modifier.width(4.dp))
                        Text(label, fontSize = ChatType.text, color = c.text)
                    }
                }
            }
            // A captured phone gives this customer a WhatsApp door before their first
            // WhatsApp message — shown only when no WhatsApp thread exists yet. A web
            // visitor's thread rides the "whatsapp" channel but is not one, so a
            // visitor who left a real number still gets the invite (to that number).
            val hasWa = p.channels.any { it.channel == "whatsapp" && !isWebVisitor(it.identifier) }
            if (!hasWa && phoneDigits != null && ctx.canReply) {
                Hint("Send this customer a WhatsApp invite (delivers the approved template to their number)") {
                    Row(
                        Modifier.clip(RoundedCornerShape(4.dp)).background(WA_GREEN).border(1.dp, Palette.WhatsAppDeep, RoundedCornerShape(4.dp))
                            .clickable(enabled = !inviteBusy) { vm.inviteToWhatsApp(phoneDigits) { url -> runCatching { uri.openUri(url) } } }
                            .padding(horizontal = 6.dp, vertical = 2.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        ChannelBadge("whatsapp", 20.dp)
                        Spacer(Modifier.width(4.dp))
                        Text(if (inviteBusy) "Sending invite…" else "Invite to WhatsApp", fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = Color.White)
                    }
                }
            }
            if (p.mergedIds.isNotEmpty()) {
                Text("+${p.mergedIds.size} merged", fontSize = ChatType.text, fontWeight = FontWeight.Medium, color = Palette.Violet600.themed())
            }
        }

        // Reach-out actions: a voice call + the approved template (re-opens the chat /
        // requests call permission). A WhatsApp chat calls on WhatsApp (a valid phone
        // needed); a Messenger chat calls on Messenger while the server says Messenger
        // calling is on (GET /calls/channels — off until read). Otherwise — and on
        // Instagram, which has no calling API — Call opens a sheet that offers a
        // WhatsApp call instead.
        val button = callButtonFor(conversation, callChannels, phoneDigits)
        val psid = (button as? CallButton.OnMessenger)?.psid
        val messengerCall = psid != null
        val platform = (button as? CallButton.Sheet)?.platform
        var platformSheet by remember { mutableStateOf(false) }
        if (platformSheet && platform != null) {
            CallOnWhatsAppSheet(
                platform, ke.co.bethanyhouse.neema.feature.calls.firstNameOf(p.name), phoneDigits,
                onCall = { phoneDigits?.let(vm::call) }, onAsk = vm::askForWhatsAppNumber, onDismiss = { platformSheet = false },
            )
        }
        if (button != null && ctx.canReply) {
            Row(Modifier.fillMaxWidth().padding(top = 12.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                ReachCallButton(
                    button, busy = callBusy, modifier = Modifier.weight(1f).webHeight(36.dp),
                    onClick = {
                        when {
                            messengerCall && psid != null -> vm.callOnMessenger(psid)
                            platform != null -> platformSheet = true
                            else -> phoneDigits?.let(vm::call)
                        }
                    },
                )
                if (phoneDigits != null) OutlinedButton(
                    onClick = { vm.sendTemplate(phoneDigits) },
                    enabled = !templateBusy,
                    modifier = Modifier.weight(1f).webHeight(36.dp),
                    shape = RoundedCornerShape(8.dp),
                    colors = ButtonDefaults.outlinedButtonColors(containerColor = if (c.isDark) c.bg3 else Palette.SageButton, contentColor = if (c.isDark) c.textMid else Palette.SageDeep),
                    border = androidx.compose.foundation.BorderStroke(1.dp, c.bg4),
                    contentPadding = PaddingValues(horizontal = 8.dp),
                ) {
                    Icon(Icons.Outlined.ChatBubbleOutline, null, modifier = Modifier.size(15.dp))
                    Spacer(Modifier.width(6.dp))
                    Text(if (templateBusy) "Sending…" else "Send template", fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, maxLines = 2, textAlign = androidx.compose.ui.text.style.TextAlign.Center)
                }
            }
        }
    }
}

@Composable
private fun QuickStats(ctx: PanelCtx) {
    val c = Neema.colors
    val convs = ctx.profile.channels.sumOf { it.conversationCount }.takeIf { it > 0 } ?: 1
    Row(Modifier.fillMaxWidth().background(c.bg2).height(IntrinsicSize.Min)) {
        // Without order access only the conversation count is shown (#441).
        val stats = (if (ctx.showOrders) listOf("Orders" to "${ctx.orderCount}", "Spent" to Fmt.currency(ctx.totalSpent)) else emptyList()) +
            ("Convs" to "$convs")
        stats.forEachIndexed { i, (label, value) ->
                Column(Modifier.weight(1f).padding(horizontal = 8.dp, vertical = 10.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                    Text(value, fontSize = ChatType.text, fontWeight = FontWeight.Bold, color = c.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text(label, fontSize = ChatType.text, color = c.textMid)
                }
                if (i < stats.size - 1) VerticalDivider(color = c.hairline)
            }
    }
}

@Composable
private fun Tabs(active: CustomerTab, activity: Boolean, onSelect: (CustomerTab) -> Unit) {
    val c = Neema.colors
    Row(Modifier.fillMaxWidth().background(c.bg2)) {
        CustomerTab.entries.filter { activity || it != CustomerTab.Activity }.forEach { t ->
            val on = t == active || (!activity && t == CustomerTab.Profile && active == CustomerTab.Activity)
            Column(
                Modifier.weight(1f).clickable(onClickLabel = t.label) { onSelect(t) },
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                // One line each, even at font scale 2.0 — the three labels never run together.
                Text(
                    if (activity) t.label.replaceFirstChar { it.uppercase() } else t.label.uppercase(), fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, letterSpacing = 1.sp,
                    color = if (on) c.text else c.muted, maxLines = 1, overflow = TextOverflow.Ellipsis,
                    modifier = if (activity) Modifier.heightIn(min = 44.dp).padding(horizontal = 4.dp, vertical = 10.dp)
                    else Modifier.padding(horizontal = 4.dp, vertical = 8.dp),
                )
                Box(Modifier.fillMaxWidth().height(2.dp).background(if (on) c.text else Color.Transparent))
            }
        }
    }
    HorizontalDivider(color = c.hairline)
}

// ── Pinned footer ───────────────────────────────────────────────────────────

/** Made-to-order enquiry (measurement form → hub production). */
@Composable
private fun EnquiryCard(vm: CustomerViewModel, canProduce: Boolean, inline: Boolean) {
    val enquiry by vm.enquiry.collectAsState()
    val pushing by vm.pushing.collectAsState()
    val e = enquiry ?: return
    val c = Neema.colors
    val green = if (c.isDark) c.gold2 else Palette.ForestInk
    if (!inline) HorizontalDivider(color = c.hairline)
    Column(Modifier.fillMaxWidth().background(c.bg2).padding(horizontal = 16.dp, vertical = 12.dp)) {
        Text("🧵 MADE-TO-ORDER REQUEST", fontSize = ChatType.text, fontWeight = FontWeight.Bold, letterSpacing = 1.2.sp, color = c.textMid,
            modifier = Modifier.padding(bottom = 8.dp))
        Column(
            Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp)).background(c.greenDim)
                .border(1.dp, c.hairline, RoundedCornerShape(8.dp)).padding(10.dp),
        ) {
            Text(e.productName?.ifEmpty { null } ?: "Custom item", fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = c.text)
            if (e.measurements.isNotEmpty()) {
                Text(e.measurements.entries.joinToString(" · ") { (k, v) -> "$k: ${v.display()}" }, fontSize = ChatType.text, color = green,
                    modifier = Modifier.padding(top = 4.dp))
            }
            e.notes?.takeIf { it.isNotEmpty() }?.let { Text("Notes: $it", fontSize = ChatType.text, color = green, modifier = Modifier.padding(top = 4.dp)) }
            when (e.status) {
                "pushed" -> Text("✓ In production" + (e.hubOrderNumber?.let { " · $it" } ?: ""), fontSize = ChatType.text,
                    fontWeight = FontWeight.SemiBold, color = c.gold2, modifier = Modifier.padding(top = 8.dp))
                "declined" -> Text("Dismissed", fontSize = ChatType.text, color = c.muted, modifier = Modifier.padding(top = 8.dp))
                else -> if (canProduce) {
                    Row(Modifier.padding(top = 8.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        TintButton(if (pushing) "Sending…" else "→ Push to production", c.gold, { vm.pushProduction() },
                            Modifier.weight(1f), filled = true, enabled = !pushing && e.pushable)
                        NeutralButton("Dismiss", { vm.declineProduction() }, textColor = c.textMid, enabled = !pushing)
                    }
                    if (!e.pushable) {
                        Text("No linked hub product — set this order up in the hub manually.", fontSize = ChatType.text, color = c.muted,
                            modifier = Modifier.padding(top = 6.dp))
                    }
                }
            }
        }
    }
    if (inline) HorizontalDivider(color = c.hairline)
}

/**
 * The panel's Call button in its app's look: WhatsApp's deep green, Messenger's
 * darker blue while Messenger calling is on, else the platform's ink for the
 * "call on WhatsApp instead" sheet. White text only on a fill it reads on.
 */
@Composable
internal fun ReachCallButton(button: CallButton, busy: Boolean, modifier: Modifier = Modifier, onClick: () -> Unit) {
    Button(
        onClick = onClick,
        // One call at a time: a second tap while dialling would say "Already in a call".
        enabled = !busy,
        modifier = modifier,
        shape = RoundedCornerShape(8.dp),
        // White text only on a fill it reads on (the web's #008069 / the platform's deep ink), never #25D366.
        colors = run {
            val fill = when (button) {
                // Messenger's darker blue behind white words (5.4:1).
                is CallButton.OnMessenger -> Color(0xFF0066D6)
                is CallButton.Sheet -> if (button.platform == CallPlatform.Messenger) Color(0xFF0066E0) else Color(0xFFD62976)
                is CallButton.OnWhatsApp -> Palette.Call.WaDeep
            }
            ButtonDefaults.buttonColors(
                containerColor = fill, contentColor = Color.White,
                disabledContainerColor = fill.copy(alpha = 0.55f), disabledContentColor = Color.White,
            )
        },
        contentPadding = PaddingValues(horizontal = 8.dp),
    ) {
        Icon(
            Icons.Default.Call,
            if (button is CallButton.OnMessenger) "Call on Messenger" else null,
            modifier = Modifier.size(15.dp),
        )
        Spacer(Modifier.width(6.dp))
        Text(if (busy) "Calling…" else "Call", fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}
