@file:OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)

package ke.co.bethanyhouse.neema.feature.conversations.customer

import ke.co.bethanyhouse.neema.feature.conversations.ChatType

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.Sort
import androidx.compose.material.icons.outlined.AccountBalanceWallet
import androidx.compose.material.icons.outlined.CalendarMonth
import androidx.compose.material.icons.outlined.ChatBubbleOutline
import androidx.compose.material.icons.outlined.Forum
import androidx.compose.material.icons.outlined.History
import androidx.compose.material.icons.outlined.Inventory2
import androidx.compose.material.icons.outlined.KeyboardArrowDown
import androidx.compose.material.icons.outlined.Link
import androidx.compose.material.icons.outlined.LocalShipping
import androidx.compose.material.icons.outlined.Person
import androidx.compose.material.icons.outlined.ReceiptLong
import androidx.compose.material.icons.outlined.Schedule
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material.icons.outlined.Verified
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import ke.co.bethanyhouse.neema.feature.conversations.InboxQueueSheet
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import ke.co.bethanyhouse.neema.app.DashboardViewModel
import ke.co.bethanyhouse.neema.core.model.PaymentEvidence
import ke.co.bethanyhouse.neema.core.ui.components.Avatar
import ke.co.bethanyhouse.neema.core.util.Fmt
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

// Port of SunriseInbox.tsx `PaymentList` / `PaymentRow` — the payment review
// desk behind the Inbox's Pending and Paid queues. Hub status is read-only.
// Staff with order management access may link a report to a suggested order.

private val deskTime: DateTimeFormatter = DateTimeFormatter.ofPattern("d MMM, HH:mm", Locale.UK).withZone(ZoneId.of("Africa/Nairobi"))

/** "8 Dec, 10:00 EAT" — always Nairobi time, as on the web desk. */
internal fun deskStamp(at: String?): String =
    evidenceMillis(at)?.let { deskTime.format(Instant.ofEpochMilli(it)) + " EAT" } ?: "Time unavailable"

/**
 * The desk for one queue: [paid] = staff-confirmed Hub orders, else customers'
 * payment reports. [onOpen] opens a chat (with its profile when `profile`).
 * [channel] narrows to one channel ("all" for every one).
 */
@Composable
fun PaymentReviewDesk(
    dash: DashboardViewModel,
    paid: Boolean,
    onOpen: (conversationId: String, profile: Boolean) -> Unit,
    modifier: Modifier = Modifier,
    channel: String = "all",
) {
    val payments = rememberPayments(dash, desk = true)
    val pay by payments.state.collectAsState()
    val access by dash.access.collectAsState()
    val canManage = access.can("manage_orders")
    val link: suspend (String, Long, Long?) -> Unit = { claim, order, previous ->
        dash.container.api.conversations.linkPayment(claim, order, previous)
        payments.refresh()
    }
    var sort by rememberSaveable(paid) { mutableStateOf(if (paid) PaymentSort.Dispatch else PaymentSort.Newest) }
    var search by rememberSaveable { mutableStateOf("") }
    var searching by rememberSaveable { mutableStateOf(false) }
    var closedOpen by rememberSaveable { mutableStateOf(false) }
    val rows = remember(pay, paid, sort, search, channel) {
        sortEvidence((if (paid) pay.paid else pay.pending).filter { evidenceMatches(it, search, channel) }, sort)
    }
    val closed = remember(pay, search, channel) {
        pay.closed.filter { evidenceMatches(it, search, channel) }.sortedByDescending { evidenceMillis(it.at) ?: Long.MIN_VALUE }
    }
    val uri = LocalUriHandler.current
    val openUrl: (String) -> Unit = { runCatching { uri.openUri(it) } }

    LazyColumn(modifier.background(Sunrise.paper), contentPadding = PaddingValues(start = 16.dp, end = 16.dp, bottom = 18.dp)) {
        item(key = "sort") {
            Row(Modifier.fillMaxWidth().heightIn(min = 40.dp), verticalAlignment = Alignment.CenterVertically) {
                val caption = when {
                    pay.error -> "Unavailable"
                    pay.loading -> "Checking Hub…"
                    else -> (if (paid) "Confirmed in Hub" else "Payment reports") + " · " + rows.size +
                        (if (pay.incomplete || pay.more) " · Partial list" else "")
                }
                Text(caption, fontSize = ChatType.text, fontWeight = FontWeight.Medium, color = Sunrise.mutedInk,
                    modifier = Modifier.weight(1f).padding(vertical = 5.dp).semantics { liveRegion = LiveRegionMode.Polite })
                Row(
                    Modifier.heightIn(min = 36.dp).clickable(role = Role.Button, onClickLabel = "Change sort") { sort = sort.next(paid) }.padding(horizontal = 6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Icon(Icons.AutoMirrored.Outlined.Sort, null, tint = Sunrise.teal, modifier = Modifier.size(15.dp))
                    Spacer(Modifier.width(6.dp))
                    Text(sort.label, fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = Sunrise.teal)
                }
                Box(
                    Modifier.size(40.dp).clickable(role = Role.Button, onClickLabel = "Search name or order") {
                        if (searching) { search = ""; searching = false } else searching = true
                    },
                    contentAlignment = Alignment.Center,
                ) { Icon(Icons.Outlined.Search, "Search name or order", tint = Sunrise.teal, modifier = Modifier.size(17.dp)) }
            }
            if (searching || search.isNotEmpty()) {
                SmallInput(search, { search = it }, "Search name or order", Modifier.fillMaxWidth().padding(bottom = 8.dp))
            }
        }
        if (pay.more || (!pay.loading && (pay.incomplete || pay.error))) item(key = "warning") {
            FlowRow(Modifier.fillMaxWidth().padding(bottom = 3.dp), horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                if (!pay.loading && (pay.incomplete || pay.error)) {
                    val u = pay.unchecked
                    Text(
                        when {
                            pay.error -> "Couldn’t load payment records."
                            u != null && u > 0 -> "$u " + (if (u == 1) "Hub order still to check" else "Hub orders still to check")
                            else -> "Some orders couldn’t be verified."
                        },
                        fontSize = ChatType.text, color = Sunrise.mutedInk, modifier = Modifier.align(Alignment.CenterVertically),
                    )
                    LinkText(if ((pay.unchecked ?: 0) > 0) "Refresh" else "Retry", onClick = payments::refresh)
                }
                if (pay.more) {
                    Row(
                        Modifier.heightIn(min = 36.dp).clickable(enabled = !pay.loading, role = Role.Button, onClick = payments::moreOrders),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Icon(Icons.Outlined.History, null, tint = Sunrise.teal.copy(alpha = if (pay.loading) 0.65f else 1f), modifier = Modifier.size(14.dp))
                        Spacer(Modifier.width(6.dp))
                        Text("Check older Hub orders", fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = Sunrise.teal.copy(alpha = if (pay.loading) 0.65f else 1f))
                    }
                }
            }
        }
        if (rows.isEmpty() && !pay.more && !pay.incomplete && !pay.loading && !pay.error) item(key = "empty") {
            Text("No matching ${if (paid) "staff-confirmed payments" else "payment claims"}.", fontSize = ChatType.text, fontWeight = FontWeight.Medium,
                color = Sunrise.mutedInk, modifier = Modifier.fillMaxWidth().padding(vertical = 25.dp), textAlign = androidx.compose.ui.text.style.TextAlign.Center)
        }
        items(rows, key = { rowKey(it) }) { PaymentRow(it, onOpen, openUrl, canManage, link) }
        if (!paid && closed.isNotEmpty()) {
            item(key = "closed") {
                HorizontalDivider(color = Sunrise.line)
                Disclosure("Cancelled and refunded reports (${closed.size})", closedOpen, Modifier.heightIn(min = 44.dp)) { closedOpen = !closedOpen }
            }
            if (closedOpen) items(closed, key = { "closed:" + rowKey(it) }) { PaymentRow(it, onOpen, openUrl, canManage, link) }
        }
    }
}

private fun rowKey(r: PaymentEvidence): String = r.claimId ?: r.hubId?.toString() ?: (r.conversationId + r.at + r.order)

@Composable
private fun Disclosure(text: String, open: Boolean, modifier: Modifier = Modifier, onToggle: () -> Unit) {
    Row(modifier.clickable(role = Role.Button, onClick = onToggle), verticalAlignment = Alignment.CenterVertically) {
        Icon(Icons.Outlined.KeyboardArrowDown, null, tint = Sunrise.teal, modifier = Modifier.size(14.dp).rotate(if (open) 0f else -90f))
        Spacer(Modifier.width(5.dp))
        Text(text, fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = Sunrise.teal)
    }
}

@Composable
private fun HubLine(icon: ImageVector, content: @Composable ColumnScope.() -> Unit) {
    Row(horizontalArrangement = Arrangement.spacedBy(9.dp)) {
        Icon(icon, null, tint = Sunrise.teal, modifier = Modifier.padding(top = 2.dp).size(15.dp))
        Column(Modifier.weight(1f), content = content)
    }
}

@Composable
private fun StateChip(icon: ImageVector, text: String, fg: Color, bg: Color) {
    Row(
        Modifier.clip(RoundedCornerShape(7.dp)).background(bg).padding(horizontal = 8.dp, vertical = 5.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(icon, null, tint = fg, modifier = Modifier.size(13.dp))
        Spacer(Modifier.width(4.dp))
        Text(text, fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = fg)
    }
}

/** One report or one confirmed order with its Hub evidence, as `PaymentRow` lays it out. */
@Composable
private fun PaymentRow(row: PaymentEvidence, onOpen: (String, Boolean) -> Unit, openUrl: (String) -> Unit,
                       canManage: Boolean, link: suspend (String, Long, Long?) -> Unit) {
    val name = row.name?.ifEmpty { null } ?: "Customer"
    val ref = row.order?.ifEmpty { null } ?: row.reference?.ifEmpty { null }
    val paid = !row.order.isNullOrEmpty() && row.reviewState.isNullOrEmpty()
    val partial = row.reviewState == "partial"
    val closed = closedReport(row)
    val reported = row.reports?.firstOrNull()?.at ?: row.at
    var sheet by rememberSaveable { mutableStateOf<String?>(null) }
    sheet?.let { initial ->
        PaymentQueueReview(row, initial == "history", canManage, link, close = { sheet = null }) { id ->
            sheet = null
            onOpen(id, false)
        }
    }
    val dark = ke.co.bethanyhouse.neema.core.ui.theme.Neema.colors.isDark
    Column(
        Modifier.fillMaxWidth().semantics { contentDescription = name + (ref?.let { " · $it" } ?: "") },
    ) {
        HorizontalDivider(color = Sunrise.line)
        Column(Modifier.padding(top = 15.dp, bottom = 10.dp, start = 2.dp, end = 2.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            // Customer · Profile
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box {
                    Avatar(name, row.avatarUrl, size = 40.dp)
                    Box(Modifier.align(Alignment.BottomEnd)) { ChannelBadge(badgeKey(row.channel, null), size = 14.dp) }
                }
                Spacer(Modifier.width(11.dp))
                Column(Modifier.weight(1f)) {
                    Text(name, fontSize = ChatType.name, fontWeight = FontWeight.Bold, color = Sunrise.ink)
                    FlowRow(Modifier.padding(top = 3.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        row.countryIso?.trim()?.uppercase()?.takeIf { Regex("^[A-Z]{2}$").matches(it) }?.let {
                            Text("${Fmt.flagEmoji(it)} ${Fmt.countryName(it)}", fontSize = ChatType.text, color = Sunrise.mutedInk)
                        }
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Icon(Icons.Outlined.CalendarMonth, null, tint = Sunrise.mutedInk, modifier = Modifier.size(13.dp))
                            Spacer(Modifier.width(5.dp))
                            Text(deskStamp(reported), fontSize = ChatType.text, color = Sunrise.mutedInk,
                                modifier = Modifier.semantics { contentDescription = (if (!row.reports.isNullOrEmpty() || !paid) "Reported " else "Confirmed ") + deskStamp(reported) })
                        }
                    }
                }
                RowButton(Icons.Outlined.Person, "Profile", "Profile for $name") { onOpen(row.conversationId, true) }
            }
            // Order
            HubLine(if (paid) Icons.Outlined.ReceiptLong else if (ref != null) Icons.Outlined.Inventory2 else Icons.Outlined.Search) {
                if (ref != null) HubOrderLink(row, openUrl) else Text("Which order was paid?", fontSize = ChatType.text, fontWeight = FontWeight.Bold, color = Sunrise.ink)
                if (!row.amount.isNullOrEmpty() && (!paid || row.confirmedAmount != null))
                    Text("Total ${evidenceAmount(row.currency, row.amount)}", fontSize = ChatType.text, color = Sunrise.mutedInk, modifier = Modifier.padding(top = 2.dp))
                if (ref == null) Text(if (!row.suggestions.isNullOrEmpty()) "Check the receipt before linking." else "No matching order found.",
                    fontSize = ChatType.text, color = Sunrise.mutedInk, modifier = Modifier.padding(top = 2.dp))
            }
            row.quote?.takeIf { it.isNotEmpty() }?.let { q ->
                HubLine(Icons.Outlined.ChatBubbleOutline) { Text(q, fontSize = ChatType.text, lineHeight = ChatType.textLine, color = Sunrise.ink) }
            }
            // Progress
            if (paid || partial) HubLine(Icons.Outlined.AccountBalanceWallet) {
                Text(evidenceAmount(row.currency, if (partial) row.confirmedAmount else row.confirmedAmount ?: row.amount) + " confirmed",
                    fontSize = ChatType.text, fontWeight = FontWeight.Bold, color = Sunrise.ink)
                val line = listOfNotNull(row.methods?.joinToString(" + ")?.ifEmpty { null },
                    if (partial) row.confirmedAt?.let(::deskStamp) else deskStamp(row.at)).joinToString(" · ")
                if (line.isNotEmpty()) Text(line, fontSize = ChatType.text, color = Sunrise.mutedInk, modifier = Modifier.padding(top = 2.dp))
                if (partial && !row.balance.isNullOrEmpty()) Text("Balance ${evidenceAmount(row.currency, row.balance)}", fontSize = ChatType.text, fontWeight = FontWeight.Bold, color = Sunrise.ink)
            }
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text("Hub status", fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = Sunrise.mutedInk, modifier = Modifier.align(Alignment.CenterVertically))
                when {
                    paid -> StateChip(Icons.Outlined.Verified, hubStatus(row), Sunrise.teal, Sunrise.teal.copy(alpha = 0.10f))
                    closed -> StateChip(Icons.Outlined.Schedule, hubStatus(row), Sunrise.mutedInk, Sunrise.subtle)
                    else -> StateChip(if (ref != null) Icons.Outlined.Schedule else Icons.Outlined.Link, hubStatus(row), Sunrise.amber, Sunrise.peach)
                }
                if (!row.fulfillment.isNullOrEmpty() && !closed)
                    StateChip(Icons.Outlined.LocalShipping, row.fulfillment, if (dark) Color(0xFFBBD5FF) else Color(0xFF3059A1), if (dark) Color(0xFF20375A) else Color(0xFFECF2FF))
            }
            FlowRow(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                RowButton(Icons.Outlined.Forum, "Open chat") { onOpen(row.conversationId, false) }
                if (!paid && !closed) RowButton(Icons.Outlined.AccountBalanceWallet, "Review payment") { sheet = "review" }
                RowButton(Icons.Outlined.History, "Payment history") { sheet = "history" }
            }
            row.reports?.takeIf { it.isNotEmpty() }?.let { reports ->
                var open by rememberSaveable(rowKey(row)) { mutableStateOf(false) }
                Disclosure("Customer " + (if (reports.size == 1) "report" else "reports (${reports.size})"), open, Modifier.heightIn(min = 40.dp)) { open = !open }
                if (open) reports.forEach { report ->
                    Row(Modifier.height(IntrinsicSize.Min)) {
                        Box(Modifier.width(2.dp).fillMaxHeight().background(Sunrise.line))
                        Column(Modifier.padding(start = 12.dp, bottom = 8.dp)) {
                            Text(deskStamp(report.at), fontSize = ChatType.text, color = Sunrise.mutedInk)
                            report.quote?.let { Text(it, fontSize = ChatType.text, color = Sunrise.ink) }
                            RowButton(Icons.Outlined.ChatBubbleOutline, "Open report chat") { onOpen(report.conversationId, false) }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun RowButton(icon: ImageVector, text: String, description: String? = null, onClick: () -> Unit) {
    Row(
        Modifier.heightIn(min = 40.dp).clickable(role = Role.Button, onClick = onClick).padding(horizontal = 4.dp)
            .then(if (description != null) Modifier.semantics { contentDescription = description } else Modifier),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(icon, null, tint = Sunrise.teal, modifier = Modifier.size(15.dp))
        Spacer(Modifier.width(5.dp))
        Text(text, fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = Sunrise.teal)
    }
}

/**
 * The inbox's Pending / Paid slot (`LocalPaymentDesk`): the tab counts, the
 * "Payment reported" chats and this desk as the queue's content. Null for a
 * viewer without conversation AND order access, so those queues stay hidden.
 * While the inbox is on screen it keeps the evidence fresh (180 s; 30 s with
 * the desk open), as `usePayments` does under the web's inbox.
 */
@Composable
fun rememberPaymentDesk(
    dash: DashboardViewModel,
    channel: String,
    onOpen: (conversationId: String, profile: Boolean) -> Unit,
): ke.co.bethanyhouse.neema.feature.conversations.PaymentDesk? {
    val payments = rememberPayments(dash)
    val pay by payments.state.collectAsState()
    val open by rememberUpdatedState(onOpen)
    if (!pay.allowed) return null
    return remember(pay, channel) {
        ke.co.bethanyhouse.neema.feature.conversations.PaymentDesk(
            pending = pay.pendingCount,
            paid = pay.paidCount,
            paidMore = pay.more,
            claims = pay.pending.map { it.conversationId }.toSet(),
            content = { paid, modifier -> PaymentReviewDesk(dash, paid, { id, profile -> open(id, profile) }, modifier, channel) },
        )
    }
}

@Composable
private fun PaymentQueueReview(row: PaymentEvidence, history: Boolean, canManage: Boolean,
                               link: suspend (String, Long, Long?) -> Unit, close: () -> Unit, open: (String) -> Unit) {
    var mismatch by rememberSaveable { mutableStateOf(false) }
    var selected by rememberSaveable { mutableStateOf<Long?>(null) }
    var busy by remember { mutableStateOf(false) }
    var failed by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    val title = if (history) "Payment history" else if (mismatch) "Reference mismatch" else "Review payment"
    val subtitle = listOfNotNull(row.name ?: "Customer", row.order ?: row.reference).joinToString(" · ")
    val suggestions = row.suggestions.orEmpty().filter { it.id in 1..9_007_199_254_740_991L && it.number.isNotBlank() }
    InboxQueueSheet(title, subtitle, { if (!busy) close() }) {
        Text(hubStatus(row), fontWeight = FontWeight.Bold)
        row.confirmedAmount?.let { Text(evidenceAmount(row.currency, it) + " confirmed in Hub") }
        row.confirmedAt?.let { Text(deskStamp(it)) }
        if (mismatch) {
            Text("Leave the report Pending while you check the reference with the customer or review the suggested orders.")
        } else {
            val reports = row.reports?.takeIf { it.isNotEmpty() } ?: row.quote?.let {
                listOf(ke.co.bethanyhouse.neema.core.model.PaymentReport(row.claimId.orEmpty(), row.conversationId, row.at, it))
            }.orEmpty()
            reports.forEach { report ->
                Column {
                    Text("Payment reported by customer", fontWeight = FontWeight.Bold)
                    Text(deskStamp(report.at))
                    report.quote?.let { Text(it) }
                    TextButton(enabled = !busy, onClick = { open(report.conversationId) }) { Text("Open report chat") }
                }
            }
        }
        val claim = row.claimId
        if (!history && canManage && !claim.isNullOrBlank() && suggestions.isNotEmpty()) {
            suggestions.forEach { option ->
                TextButton(enabled = !busy, onClick = { selected = option.id; failed = false }) {
                    Text(if (selected == option.id) "Selected: ${option.number}" else option.number)
                }
            }
            TextButton(enabled = !busy && selected != null, onClick = {
                val order = selected ?: return@TextButton
                busy = true
                failed = false
                scope.launch {
                    try {
                        link(claim, order, row.hubId.takeIf { row.linkedByStaff })
                        close()
                    } catch (cancelled: CancellationException) {
                        throw cancelled
                    } catch (_: Exception) {
                        failed = true
                    } finally {
                        busy = false
                    }
                }
            }) { Text("Link order") }
        }
        if (failed) Text("Couldn’t confirm the order link. Close and refresh the report before retrying.")
        if (!history && !mismatch) TextButton(enabled = !busy, onClick = { mismatch = true }) { Text("Reference mismatch") }
        TextButton(enabled = !busy, onClick = { open(row.conversationId) }) { Text("Open chat") }
        TextButton(enabled = !busy, onClick = close) { Text("Done") }
    }
}
