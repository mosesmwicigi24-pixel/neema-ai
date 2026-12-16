@file:OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)

package ke.co.bethanyhouse.neema.feature.conversations.customer

import ke.co.bethanyhouse.neema.feature.conversations.ChatType

import androidx.compose.animation.animateContentSize
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.OpenInNew
import androidx.compose.material.icons.outlined.AccountBalance
import androidx.compose.material.icons.outlined.ChatBubbleOutline
import androidx.compose.material.icons.outlined.History
import androidx.compose.material.icons.outlined.KeyboardArrowDown
import androidx.compose.material.icons.outlined.NorthEast
import androidx.compose.material.icons.outlined.Schedule
import androidx.compose.material.icons.outlined.Verified
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.compose.viewModel
import ke.co.bethanyhouse.neema.R
import ke.co.bethanyhouse.neema.app.DashboardViewModel
import ke.co.bethanyhouse.neema.core.model.ActivityEvent
import ke.co.bethanyhouse.neema.core.model.Conversation
import ke.co.bethanyhouse.neema.core.model.PaymentEvidence
import ke.co.bethanyhouse.neema.core.model.WorkspaceHold
import ke.co.bethanyhouse.neema.core.model.WorkspaceQuote
import ke.co.bethanyhouse.neema.core.perm.Perms
import ke.co.bethanyhouse.neema.core.util.AppClock
import ke.co.bethanyhouse.neema.core.ui.theme.Neema
import ke.co.bethanyhouse.neema.core.util.Fmt
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.launch

// Port of components/views/CustomerJourney.tsx — the conversation's Activity:
// key updates across the customer's channels, with the read-only Hub payment
// evidence of this chat beside them. Nothing here acts on a payment.

/** The Sunrise inbox's inks (SunriseInbox.module.css), light and dark. */
internal object Sunrise {
    val ink: Color @Composable get() = if (Neema.colors.isDark) Color(0xFFF3FAF6) else Color(0xFF18332B)
    val mutedInk: Color @Composable get() = if (Neema.colors.isDark) Color(0xFFB2C7C2) else Color(0xFF536B63)
    val line: Color @Composable get() = if (Neema.colors.isDark) Color(0xFF314359) else Color(0xFFE4EBE6)
    val paper: Color @Composable get() = if (Neema.colors.isDark) Color(0xFF101B30) else Color.White
    val subtle: Color @Composable get() = if (Neema.colors.isDark) Color(0xFF1D2C41) else Color(0xFFF3F6F4)
    val teal: Color @Composable get() = if (Neema.colors.isDark) Color(0xFF57E8BC) else Color(0xFF007761)
    val amber: Color @Composable get() = if (Neema.colors.isDark) Color(0xFFFFBF60) else Color(0xFF9E4C00)
    val peach: Color @Composable get() = if (Neema.colors.isDark) Color(0xFF432F1D) else Color(0xFFFFF0D6)
    /** `--journey-amber`: Neema's own rail and ring. */
    val journeyAmber = Color(0xFFF59E0C)
    val neemaMarker: Color @Composable get() = if (Neema.colors.isDark) Color(0xFF362A22) else Color(0xFFFFF5E7)
}

/**
 * The person-scoped ledger for one chat (GET /admin/conversations/{id}/activity?level=customer),
 * read on open and each minute while shown and in the foreground. One per
 * scope (chat, person, viewer, access): a slow answer for the previous chat
 * can never flash in the next customer's Activity.
 */
class JourneyViewModel(private val dash: DashboardViewModel, private val conversationId: String) : ViewModel() {
    data class Ledger(
        val events: List<ActivityEvent>,
        val ordersVisible: Boolean,
        val failed: Boolean = false,
        val hold: WorkspaceHold? = null,
        val quote: WorkspaceQuote? = null,
    )

    private val _ledger = MutableStateFlow<Ledger?>(null)
    /** null while the first read is in flight. */
    val ledger: StateFlow<Ledger?> = _ledger.asStateFlow()
    private val shown = MutableStateFlow(0)
    private val retries = MutableStateFlow(0)

    init {
        viewModelScope.launch {
            combine(shown, dash.foreground, retries) { s, fg, r -> Triple(s > 0, fg, r) }.collectLatest { (on, fg, _) ->
                if (!on || !fg) return@collectLatest
                while (true) {
                    load()
                    delay(60_000)
                }
            }
        }
    }

    private suspend fun load() {
        try {
            val r = dash.api.conversations.journey(conversationId)
            _ledger.value = Ledger(r.events, ordersVisible = r.ordersVisible == true, hold = r.hold, quote = r.quote.takeIf { r.ordersVisible == true })
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            _ledger.value = Ledger(emptyList(), ordersVisible = false, failed = true)
        }
    }

    fun onShown() { shown.value++ }
    fun onHidden() { shown.value-- }
    fun retry() { _ledger.value = null; retries.value++ }
}

@Composable
fun rememberJourney(dash: DashboardViewModel, conversation: Conversation): JourneyViewModel {
    val access by dash.access.collectAsState()
    val session by dash.session.collectAsState()
    val scope = listOf(conversation.id, conversation.personId, session?.agentId, access.can(Perms.VIEW_ORDERS)).toString()
    val journey: JourneyViewModel = viewModel(key = "journey:$scope") { JourneyViewModel(dash, conversation.id) }
    DisposableEffect(journey) {
        journey.onShown()
        onDispose { journey.onHidden() }
    }
    return journey
}

internal fun WorkspaceHold.isActive(): Boolean = (Fmt.millis(until) ?: 0) > AppClock.now()

@Composable
internal fun WorkspaceWaitingCard(hold: WorkspaceHold) {
    val at = hold.checkInAt ?: hold.until
    Column(Modifier.fillMaxWidth().background(Sunrise.peach).padding(horizontal = 14.dp, vertical = 9.dp)) {
        Text("Waiting · ${hold.reason}", fontSize = ChatType.name, fontWeight = FontWeight.Bold, color = Sunrise.amber)
        Text((if (hold.checkInAt != null) "Check-in" else "Pause until") + " · ${Fmt.dayLabel(at)} · ${Fmt.time(at)}",
            fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = Sunrise.amber)
        Text("Automatic sales follow-ups are paused", fontSize = ChatType.text, color = Sunrise.amber)
    }
}

/** The shared payment evidence (one per screen), shown while [desk] or a strip is on screen. */
@Composable
fun rememberPayments(dash: DashboardViewModel, desk: Boolean = false): PaymentsViewModel {
    val vm: PaymentsViewModel = viewModel(key = "payments") { PaymentsViewModel(dash) }
    DisposableEffect(vm, desk) {
        vm.onShown(desk)
        onDispose { vm.onHidden(desk) }
    }
    return vm
}

/**
 * The Activity panel. [closeLabel] says where closing goes ("Close activity"
 * beside the thread on a tablet, "Back to chat" on a phone). [onOpenChat]
 * opens another of the customer's chats from a "View chat" link; the open
 * chat's own link just closes the panel.
 */
@Composable
fun CustomerJourney(
    dash: DashboardViewModel,
    conversation: Conversation,
    ledger: JourneyViewModel.Ledger?,
    retry: () -> Unit,
    onClose: () -> Unit,
    onOpenChat: (String, String?, String?) -> Unit,
    modifier: Modifier = Modifier,
    closeLabel: String = "Back to chat",
) {
    val payments = rememberPayments(dash)
    val pay by payments.state.collectAsState()
    val ordersAllowed = pay.allowed && ledger?.ordersVisible == true
    val evidence = remember(pay, conversation.id, conversation.personId) { pay.forThread(conversation) }
    val entries = remember(ledger, evidence, ordersAllowed) { journeyEntries(ledger?.events ?: emptyList(), evidence, ordersAllowed).asReversed() }
    val loading = ledger == null
    val uri = LocalUriHandler.current
    val open: (String) -> Unit = { url -> runCatching { uri.openUri(url) } }

    Column(modifier.background(Sunrise.paper)) {
        Row(Modifier.fillMaxWidth().padding(start = 15.dp, end = 6.dp, top = 4.dp, bottom = 4.dp), verticalAlignment = Alignment.CenterVertically) {
            Text("Activity history", fontSize = ChatType.name, fontWeight = FontWeight.ExtraBold, color = Sunrise.ink,
                modifier = Modifier.weight(1f).semantics { heading() })
            LinkText(closeLabel, onClick = onClose)
        }
        FlowRow(
            Modifier.fillMaxWidth().padding(start = 16.dp, end = 16.dp, bottom = 10.dp),
            horizontalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            val small = ChatType.text
            Text("Key updates across channels", fontSize = small, color = Sunrise.mutedInk, modifier = Modifier.align(Alignment.CenterVertically))
            if (ledger?.failed == true) LinkText("Activity unavailable · Retry", onClick = retry)
            if (loading) Text("Loading activity…", fontSize = small, color = Sunrise.mutedInk, modifier = Modifier.align(Alignment.CenterVertically))
            if (pay.allowed && pay.error) Text("Payment records unavailable", fontSize = small, color = Sunrise.mutedInk, modifier = Modifier.align(Alignment.CenterVertically))
            else if (pay.allowed && pay.partial) Text("Payment list incomplete", fontSize = small, color = Sunrise.mutedInk, modifier = Modifier.align(Alignment.CenterVertically))
        }
        HorizontalDivider(color = Sunrise.line)

        if (entries.isEmpty() && !loading && ledger?.failed != true) {
            Text("No activity yet.", fontSize = ChatType.text, color = Sunrise.mutedInk, modifier = Modifier.padding(16.dp))
        }
        LazyColumn(Modifier.weight(1f).fillMaxWidth(), contentPadding = PaddingValues(start = 12.dp, end = 12.dp, top = 10.dp, bottom = 15.dp)) {
            items(entries.size, key = { entries[it].key }) { i ->
                val entry = entries[i]
                val at = entry.at?.takeIf { evidenceMillis(it) != null }
                val prevAt = if (i > 0) entries[i - 1].at else null
                if (at != null && (i == 0 || Fmt.dayLabel(prevAt) != Fmt.dayLabel(at))) {
                    Text(Fmt.dayLabel(at), fontSize = ChatType.text, fontWeight = FontWeight.Bold, color = Sunrise.mutedInk,
                        modifier = Modifier.padding(vertical = 10.dp).semantics { heading() })
                }
                JourneyRow(entry, at, last = i == entries.size - 1, ordersAllowed,
                    onOpenUrl = open, onOpenChat = onOpenChat)
            }
        }
    }
}

@Composable
private fun JourneyRow(
    entry: JourneyEntry, at: String?, last: Boolean, ordersAllowed: Boolean,
    onOpenUrl: (String) -> Unit, onOpenChat: (String, String?, String?) -> Unit,
) {
    val event = (entry as? JourneyEntry.Activity)?.event
    val pay = (entry as? JourneyEntry.Payment)?.evidence
    val fromNeema = event?.actor == "neema"
    val paid = pay?.order?.isNotEmpty() == true
    val customerHref = if (ordersAllowed && event?.kind == "website_handoff") hubRecordHref(HubRecord.Customer, event.hubCustomerId) else null
    val orderHref = if (ordersAllowed && event?.kind == "order") hubRecordHref(HubRecord.Order, event.hubOrderId) else null
    val source = event?.sourceConversationId ?: pay?.takeIf { !it.claimId.isNullOrEmpty() }?.conversationId
    val rail = if (fromNeema) Sunrise.journeyAmber else Sunrise.teal
    val marker = 28.dp
    val timeWidth = 56.dp
    val gap = 9.dp
    Row(
        Modifier.fillMaxWidth().drawBehind {
            if (!last) {
                val x = (timeWidth + gap + marker / 2).toPx()
                drawLine(rail, Offset(x, (6.dp + marker).toPx()), Offset(x, size.height + 8.dp.toPx()), strokeWidth = 2.dp.toPx())
            }
        }.padding(top = 8.dp, bottom = 14.dp),
        horizontalArrangement = Arrangement.spacedBy(gap),
    ) {
        Text(if (at != null) Fmt.time(at) else "—", fontSize = ChatType.text, color = Sunrise.mutedInk,
            modifier = Modifier.width(timeWidth).padding(top = 7.dp))
        Box(
            Modifier.size(marker).clip(CircleShape).background(if (fromNeema) Sunrise.neemaMarker else Sunrise.subtle)
                .then(if (fromNeema) Modifier.drawBehind { drawCircle(Sunrise.journeyAmber, radius = size.minDimension / 2 - 0.75.dp.toPx(), style = androidx.compose.ui.graphics.drawscope.Stroke(1.5.dp.toPx())) } else Modifier),
            contentAlignment = Alignment.Center,
        ) {
            when {
                fromNeema -> Icon(painterResource(R.drawable.ic_stat_neema), null, tint = Sunrise.amber, modifier = Modifier.size(16.dp))
                pay != null -> Icon(if (paid) Icons.Outlined.Verified else Icons.Outlined.Schedule, null, tint = Sunrise.teal, modifier = Modifier.size(15.dp))
                else -> Icon(Icons.Outlined.History, null, tint = Sunrise.teal, modifier = Modifier.size(15.dp))
            }
        }
        val status = pay != null
        Column(
            Modifier.weight(1f)
                .then(if (status) Modifier.clip(RoundedCornerShape(10.dp)).background(if (paid) Sunrise.subtle else Sunrise.peach).padding(horizontal = 14.dp, vertical = 11.dp)
                else Modifier.padding(top = 4.dp)),
        ) {
            val ink = when { pay != null -> if (paid) Sunrise.teal else Sunrise.amber; fromNeema -> Sunrise.amber; else -> Sunrise.ink }
            if (event != null) {
                val title = (if (event.kind == "order") "Order history · " else "") + event.label + ((event.count ?: 1).takeIf { it > 1 }?.let { " ×$it" } ?: "")
                Text(title, fontSize = ChatType.name, fontWeight = FontWeight.Bold, color = ink,
                    modifier = if (fromNeema) Modifier.semantics { contentDescription = "Neema · $title" } else Modifier)
                event.detail?.takeIf { it.isNotEmpty() }?.let { Text(it, fontSize = ChatType.text, lineHeight = ChatType.textLine, color = Sunrise.mutedInk, modifier = Modifier.padding(top = 4.dp)) }
                event.dueAt?.takeIf { evidenceMillis(it) != null }?.let {
                    Text("Scheduled for ${Fmt.dayLabel(it)} · ${Fmt.time(it)}", fontSize = ChatType.text, color = Sunrise.mutedInk)
                }
                if (customerHref != null) JourneyLink("Hub customer #${event.hubCustomerId}") { onOpenUrl(customerHref) }
                if (orderHref != null) JourneyLink("Hub order ${event.hubOrderNumber?.ifEmpty { null } ?: "#${event.hubOrderId}"}") { onOpenUrl(orderHref) }
            }
            if (pay != null) {
                Text(if (paid) "Staff confirmed in Hub" else "Customer reported payment", fontSize = ChatType.text, fontWeight = FontWeight.Bold, color = ink)
                if (hubOrderHref(pay) != null) {
                    val paidAmount = if (paid) listOfNotNull(pay.currency, pay.amount).filter { it.isNotEmpty() }.joinToString(" ") else ""
                    Row(Modifier.padding(top = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                        HubOrderLink(pay, onOpenUrl, color = ink)
                        if (paidAmount.isNotEmpty()) Text(" · $paidAmount", fontSize = ChatType.text, color = ink)
                    }
                } else Text(evidenceDescription(pay), fontSize = ChatType.text, lineHeight = ChatType.textLine, color = ink, modifier = Modifier.padding(top = 4.dp))
                if (paid) {
                    var open by rememberSaveable(entry.key) { mutableStateOf(false) }
                    Text("Review details", fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = ink,
                        modifier = Modifier.padding(top = 7.dp).clickable(role = Role.Button, onClickLabel = if (open) "Hide details" else "Show details") { open = !open })
                    if (open) EvidenceDetail(pay, onOpenUrl, compact = true)
                }
            }
            if (source != null) JourneyLink("View chat") { onOpenChat(source, at, event?.sourceMessageId) }
        }
    }
}

@Composable
private fun JourneyLink(text: String, onClick: () -> Unit) {
    Row(
        Modifier.padding(top = 5.dp).heightIn(min = 24.dp).clickable(role = Role.Button, onClick = onClick),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(text, fontSize = ChatType.text, fontWeight = FontWeight.Bold, color = Sunrise.teal, textDecoration = TextDecoration.Underline)
        Spacer(Modifier.width(4.dp))
        Icon(Icons.Outlined.NorthEast, null, tint = Sunrise.teal, modifier = Modifier.size(13.dp))
    }
}

@Composable
internal fun LinkText(text: String, color: Color = Sunrise.teal, onClick: () -> Unit) {
    Box(Modifier.heightIn(min = 36.dp).clickable(role = Role.Button, onClick = onClick).padding(horizontal = 6.dp), contentAlignment = Alignment.Center) {
        Text(text, fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = color)
    }
}

/**
 * `HubOrderLink`: a confirmed order's receipt, or the verified order a report
 * names, opened in the Hub by its numeric id. Without a verified id it is
 * plain text — never a link built from customer text.
 */
@Composable
internal fun HubOrderLink(row: PaymentEvidence, onOpenUrl: (String) -> Unit, color: Color = Sunrise.teal) {
    val href = if (!row.order.isNullOrEmpty()) hubReceiptHref(row) else hubOrderHref(row)
    val label = hubOrderLabel(row)
    if (href == null) { Text(label, fontSize = ChatType.text, fontWeight = FontWeight.Bold, color = Sunrise.ink); return }
    Row(
        Modifier.heightIn(min = 36.dp).clickable(role = Role.Button, onClickLabel = "Open order in Hub") { onOpenUrl(href) }
            .semantics { contentDescription = "$label · Open order in Hub" },
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(label, fontSize = ChatType.text, fontWeight = FontWeight.Bold, color = color, textDecoration = TextDecoration.Underline)
        Spacer(Modifier.width(6.dp))
        Icon(Icons.AutoMirrored.Outlined.OpenInNew, null, tint = color, modifier = Modifier.size(13.dp))
    }
}

/** `EvidenceDetail`: what the customer said or which order, beside what the Hub says about it. */
@Composable
internal fun EvidenceDetail(row: PaymentEvidence, onOpenUrl: (String) -> Unit, compact: Boolean = false) {
    val size = ChatType.text
    val order = !row.order.isNullOrEmpty()
    @Composable fun Heading(icon: ImageVector, text: String) = Row(verticalAlignment = Alignment.CenterVertically) {
        Icon(icon, null, tint = Sunrise.ink, modifier = Modifier.size(14.dp))
        Spacer(Modifier.width(6.dp))
        Text(text, fontSize = ChatType.text, fontWeight = FontWeight.Bold, color = Sunrise.ink)
    }
    @Composable fun Body(text: String) = Text(text, fontSize = size, lineHeight = 15.sp, color = Sunrise.ink, modifier = Modifier.padding(top = 4.dp))
    @Composable fun Muted(text: String) = Text(text, fontSize = size, color = Sunrise.mutedInk, modifier = Modifier.padding(top = 4.dp))
    FlowRow(Modifier.fillMaxWidth().padding(vertical = 9.dp), horizontalArrangement = Arrangement.spacedBy(10.dp), verticalArrangement = Arrangement.spacedBy(10.dp), maxItemsInEachRow = 2) {
        Column(Modifier.weight(1f).widthIn(min = 160.dp)) {
            Heading(Icons.Outlined.ChatBubbleOutline, if (order) "Order" else "Customer message")
            if (order) HubOrderLink(row, onOpenUrl)
            else Body(row.quote?.ifEmpty { null } ?: "No exact message linked. Check the conversation.")
            if (order) Body("Total ${row.currency.orEmpty()} ${row.amount.orEmpty()}" + (row.fulfillment?.ifEmpty { null }?.let { " · $it" } ?: ""))
        }
        Column(Modifier.weight(1f).widthIn(min = 160.dp)) {
            Heading(Icons.Outlined.AccountBalance, "Hub status")
            Body(hubStatus(row))
            when {
                order -> Muted(listOfNotNull(row.currency, row.confirmedAmount ?: row.amount).filter { it.isNotEmpty() }.joinToString(" "))
                !row.reference.isNullOrEmpty() -> HubOrderLink(row, onOpenUrl)
                else -> Muted(evidenceDescription(row))
            }
            if (row.reviewState == "partial") Body("${row.currency.orEmpty()} ${row.confirmedAmount.orEmpty()} confirmed · Balance ${row.currency.orEmpty()} ${row.balance.orEmpty()}")
            row.methods?.takeIf { it.isNotEmpty() }?.let { Body(it.joinToString(" + ")) }
        }
    }
}

/**
 * `ThreadPayments`: the strip above a conversation when this chat reported a
 * payment or has a Hub-confirmed order. Read-only: "Review" opens the evidence.
 */
@Composable
fun ThreadPayments(dash: DashboardViewModel, conversation: Conversation, modifier: Modifier = Modifier) {
    val payments = rememberPayments(dash)
    val pay by payments.state.collectAsState()
    val rows = remember(pay, conversation.id, conversation.personId) { pay.forThread(conversation) }
    if (rows.isEmpty()) return
    var expanded by rememberSaveable(conversation.id) { mutableStateOf(false) }
    val paid = !rows[0].order.isNullOrEmpty()
    val tint = if (paid) Sunrise.teal else Sunrise.amber
    val uri = LocalUriHandler.current
    Column(modifier.fillMaxWidth().heightIn(max = 280.dp).background(Sunrise.paper).animateContentSize()) {
        Row(
            Modifier.fillMaxWidth().heightIn(min = 40.dp).background(if (paid) Sunrise.subtle else Sunrise.peach)
                .clickable(role = Role.Button, onClickLabel = if (expanded) "Close payment review" else "Review payment") { expanded = !expanded }
                .padding(horizontal = 14.dp, vertical = 9.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Icon(if (paid) Icons.Outlined.Verified else Icons.Outlined.Schedule, null, tint = tint, modifier = Modifier.size(16.dp))
            Column(Modifier.weight(1f)) {
                Text(if (paid) "Hub confirmed · ${rows[0].order}" else "Payment reported · ${hubStatus(rows[0])}",
                    fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = tint)
                if (pay.partial) Text("Partial list", fontSize = ChatType.text, color = tint)
            }
            Text((if (expanded) "Close" else "Review") + (if (rows.size > 1) " (${rows.size})" else ""),
                fontSize = ChatType.text, fontWeight = FontWeight.Bold, color = tint)
            Icon(Icons.Outlined.KeyboardArrowDown, null, tint = tint, modifier = Modifier.size(14.dp).rotate(if (expanded) 180f else 0f))
        }
        if (expanded) {
            LazyColumn(Modifier.fillMaxWidth()) {
                items(rows.size) { i ->
                    val row = rows[i]
                    Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 11.dp)) {
                        Text(Fmt.dateTime(row.at), fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = Sunrise.mutedInk)
                        EvidenceDetail(row, { url -> runCatching { uri.openUri(url) } })
                    }
                    HorizontalDivider(color = Sunrise.line)
                }
            }
        }
    }
}
