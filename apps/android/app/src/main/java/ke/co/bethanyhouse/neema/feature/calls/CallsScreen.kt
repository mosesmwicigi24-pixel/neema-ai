package ke.co.bethanyhouse.neema.feature.calls

import android.content.Intent
import android.net.Uri
import android.provider.Settings
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.wrapContentHeight
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Pause
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.minimumInteractiveComponentSize
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.exoplayer.ExoPlayer
import ke.co.bethanyhouse.neema.BuildConfig
import ke.co.bethanyhouse.neema.app.DashboardViewModel
import ke.co.bethanyhouse.neema.core.model.Call
import ke.co.bethanyhouse.neema.core.model.Conversation
import ke.co.bethanyhouse.neema.core.ui.theme.ChannelColors
import ke.co.bethanyhouse.neema.core.ui.theme.Palette
import ke.co.bethanyhouse.neema.core.ui.theme.TabularNums
import ke.co.bethanyhouse.neema.core.util.Fmt
import ke.co.bethanyhouse.neema.core.util.MinuteTicker
import ke.co.bethanyhouse.neema.core.util.RestoreUi
import ke.co.bethanyhouse.neema.feature.conversations.customer.CustomerPanel
import ke.co.bethanyhouse.neema.feature.orders.pressedOn
import ke.co.bethanyhouse.neema.feature.orders.touchCell
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive

/**
 * The web's `avatarColor`: `[...s].reduce((a, c) => a + c.charCodeAt(0))` —
 * one term per code point, taking its FIRST UTF-16 unit (so an emoji adds its
 * high surrogate once, not both halves).
 */
internal fun avatarIndex(s: String): Int {
    val src = s.ifEmpty { "?" }
    var sum = 0
    var i = 0
    while (i < src.length) {
        sum += src[i].code
        i += Character.charCount(src.codePointAt(i))
    }
    return sum % Palette.Call.Avatars.size
}

/**
 * The row's `who`: name, else +wa_id, else "Messenger caller" on Messenger
 * (a PSID is never shown), else "Unknown caller" (a blank name falls through too).
 */
internal fun rowWho(c: Call): String =
    c.name?.takeIf { it.isNotBlank() } ?: c.waId?.takeIf { it.isNotEmpty() }?.let { "+$it" }
        ?: if (channelOf(c.channel) == MESSENGER) MESSENGER_CALLER else "Unknown caller"

/**
 * The row's initials: who minus its first "+", first letter of the first two
 * words, upper-cased. A word starting with an emoji keeps the whole emoji (the
 * web's w[0] takes half a surrogate pair and draws a broken glyph).
 */
internal fun initialsOf(who: String): String =
    who.replaceFirst("+", "").split(Regex("\\s+")).filter { it.isNotEmpty() }
        .map { firstGlyph(it) }.take(2).joinToString("").uppercase()

internal fun firstGlyph(s: String): String = if (s.isEmpty()) "" else s.substring(0, Character.charCount(s.codePointAt(0)))

/** A recording_url is absolute when the server knows its public base, else a bare filename under /api/admin/media. */
private fun recordingUrl(raw: String): String =
    if (raw.startsWith("http://") || raw.startsWith("https://")) raw
    else "${BuildConfig.NEEMA_BASE_URL.trimEnd('/')}/api/admin/media/${raw.substringAfterLast('/')}"

/**
 * Calls — history and details from the Neema Figma prototype
 * (components/views/CallsView.tsx, CALLING_UX.md §7): All calls · Follow-ups,
 * each day's "Needs follow-up" first, then answered calls, audio failures and
 * the other calls folded away; a call back asks first. A row opens its
 * details: who, the outcome, Call back · Open chat, the recording & notes, the
 * timeline, and the customer. Phone: the details replace the history; tablet
 * (the desktop workspace, #462): side by side, the newest follow-up open, and
 * the latest answered callback shown above it.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun CallsScreen(
    dash: DashboardViewModel,
    /** Tests only: fixes what the system allows instead of asking it. */
    readinessOverride: CallReadiness? = null,
) {
    val vm: CallsViewModel = viewModel { CallsViewModel(dash) }
    RestoreUi(vm)
    val calls by vm.calls.collectAsStateWithLifecycle()
    val refreshing by vm.refreshing.collectAsStateWithLifecycle()
    val loadError by vm.loadError.collectAsStateWithLifecycle()
    val followUpsOnly by vm.followUpsOnly.collectAsStateWithLifecycle()
    val channelFilter by vm.channelFilter.collectAsStateWithLifecycle()
    val channels by vm.channels.collectAsStateWithLifecycle()
    val selected by vm.selected.collectAsStateWithLifecycle()
    val transcript by vm.transcript.collectAsStateWithLifecycle()
    val confirm by vm.confirm.collectAsStateWithLifecycle()
    val lastCallback by vm.lastCallback.collectAsStateWithLifecycle()
    val dismissed by vm.dismissedCallback.collectAsStateWithLifecycle()
    val callState by dash.container.calls.state.collectAsStateWithLifecycle()
    val focusKey by dash.callsFocusKey.collectAsStateWithLifecycle()
    val restriction by dash.container.calls.restriction.collectAsStateWithLifecycle()

    LaunchedEffect(focusKey, calls) { focusKey?.let { if (calls != null) vm.consumeFocus(it) } }

    ke.co.bethanyhouse.neema.core.util.TrackShown(vm.life)
    val list = calls
    val followUps = remember(list) { list.orEmpty().count { it.followUpOpen } }
    // Messenger shows up (header words, the app filter) once it can call or any call was on it.
    val anyMessenger = remember(list, channels) {
        channels?.messenger?.let { it.inbound || it.outbound } == true || list.orEmpty().any { channelOf(it.channel) == MESSENGER }
    }
    val app = if (anyMessenger) channelFilter else "all"
    val shown = remember(list, followUpsOnly, app) {
        list?.filter { (!followUpsOnly || it.followUpOpen) && (app == "all" || channelOf(it.channel) == app) }
    }
    val callbacks = remember(list) { callBackHistory(list.orEmpty()) }
    val sel = selected
    val ctx = LocalContext.current
    val backgroundLive by dash.container.prefs.backgroundLive.collectAsStateWithLifecycle()
    var readiness by remember { mutableStateOf(readinessOverride ?: CallReadiness.of(ctx, backgroundLive)) }
    // Re-check on return from the system settings page, and when the toggle changes.
    LifecycleResumeEffect(readinessOverride, backgroundLive) {
        readiness = readinessOverride ?: CallReadiness.of(ctx, backgroundLive)
        onPauseOrDispose {}
    }
    // No second call while one rings, is placed, live or ending.
    val callBusy = callState.live

    // Held here, not in the history: on a phone the details replace it,
    // and back from them must land where the agent was scrolled, not at the top.
    val logState = rememberLazyListState()

    MinuteTicker {
    BoxWithConstraints(Modifier.fillMaxSize().background(callsColors.bg)) {
        val wide = maxWidth >= 840.dp
        BackHandler(enabled = sel != null && !wide) { vm.select(null) }
        // Tablet: the latest answered callback stands above the open call.
        val newestCallback = remember(list, callbacks) { latestAnsweredCallback(list.orEmpty(), callbacks) }
        val latest = if (wide) newestCallback else null
        // What opens first: the newest follow-up, else the newest call that isn't that callback.
        val first = remember(shown, latest) { shown?.let { firstToOpen(it, latest) } }
        val ids = remember(shown, first) {
            shown.orEmpty().map { it.id }.let { all -> first?.let { f -> listOf(f.id) + all.filter { it != f.id } } ?: all }
        }
        var autoPicked by rememberSaveable { mutableStateOf<String?>(null) }
        LaunchedEffect(wide, first?.id, sel?.id, followUpsOnly, app) {
            val next = detailsPick(wide, ids, sel?.id, autoPicked)
            if (next.select != sel?.id) vm.select(next.select?.let { id -> shown?.find { it.id == id } })
            autoPicked = next.autoPicked
        }
        val view = detailsPick(wide, ids, sel?.id, autoPicked).select
            ?.let { id -> if (id == sel?.id) sel else shown?.find { it.id == id } }
        val recent = latest?.takeIf { it.callId != dismissed && it.callId != view?.callId }
        val narrowTablet = maxWidth < 1080.dp
        val tiny = maxWidth < 360.dp

        val callbackResult = lastCallback?.let { callbacks[it.originalId] }
        val changed = callbackResult?.takeIf { it.attempt.callId != lastCallback?.previousAttempt }
        val caughtUp = list != null && followUps == 0 && loadError == null

        PullToRefreshBox(isRefreshing = refreshing, onRefresh = vm::refresh, modifier = Modifier.fillMaxSize()) {
            Row(
                Modifier.fillMaxSize().padding(horizontal = if (wide) (if (narrowTablet) 16.dp else 24.dp) else if (tiny) 14.dp else 24.dp),
                horizontalArrangement = Arrangement.spacedBy(if (narrowTablet) 16.dp else 24.dp, Alignment.CenterHorizontally),
            ) {
                if (wide || view == null) {
                    CallHistory(
                        modifier = Modifier.widthIn(max = if (wide) 520.dp else 600.dp).weight(1f, fill = false).fillMaxWidth(),
                        vm = vm, state = logState, shown = shown, followUps = followUps, followUpsOnly = followUpsOnly,
                        selectedIds = setOfNotNull(view?.callId, recent?.callId), latestCallback = latest, callbacks = callbacks,
                        anyMessenger = anyMessenger, channelFilter = app, wide = wide, callBusy = callBusy,
                        readiness = readiness, loadError = loadError, refreshing = refreshing,
                        restriction = restriction, onDismissRestriction = dash.container.calls::dismissRestriction,
                        onStayConnected = { dash.container.prefs.setBackgroundLive(true) },
                        changed = changed, caughtUp = caughtUp,
                    )
                }
                if (view != null || recent != null) {
                    Column(
                        (if (wide) Modifier.width(if (narrowTablet) 360.dp else 402.dp) else Modifier.widthIn(max = 600.dp).fillMaxWidth())
                            .fillMaxHeight().verticalScroll(rememberScrollState())
                            .padding(top = if (wide) 24.dp else 8.dp, bottom = 30.dp)
                            .semantics { contentDescription = "Open call details" },
                    ) {
                        recent?.let {
                            CallDetail(dash, vm, it, recent = true, wide = wide, callBusy = callBusy, transcript = null)
                        }
                        view?.let { c ->
                            CallDetail(dash, vm, c, recent = false, wide = wide, callBusy = callBusy, transcript = transcript)
                            CustomerSection(dash, vm, c, wide)
                        }
                    }
                }
            }
        }
        confirm?.let { c -> CallbackDialog(c, wide, callBusy, onCancel = { vm.confirm.value = null }, onConfirm = { vm.confirmCallBack(callbacks) }) }
    }
    }
}

/** A day header, then its rows (the log is newest first, so days come in order). */
internal sealed interface LogItem {
    /** [key] is unique even if a day shows twice (rows out of order): a repeated lazy key crashes. */
    data class Day(val label: String, val key: String = "day:$label") : LogItem
    data class Row(val call: Call, val key: String) : LogItem
}

internal fun logItems(rows: List<Call>): List<LogItem> {
    val keys = rowKeys(rows)
    val out = ArrayList<LogItem>(rows.size + 8)
    var day: String? = null
    val seen = HashMap<String, Int>()
    rows.forEachIndexed { i, c ->
        val d = Fmt.dayLabel(c.startedAt).ifEmpty { "Earlier" }
        if (d != day) {
            val n = seen.merge(d, 1, Int::plus) ?: 1
            out += LogItem.Day(d, if (n == 1) "day:$d" else "day:$d#$n"); day = d
        }
        out += LogItem.Row(c, keys[i])
    }
    return out
}

/**
 * A stable, unique key per row: the row id (else the Meta call id), with a
 * suffix for a repeat — a lazy list refuses duplicate keys, and a log that
 * holds the same call twice must still draw.
 */
internal fun rowKeys(rows: List<Call>): List<String> {
    val seen = HashMap<String, Int>(rows.size * 2)
    return rows.map { c ->
        val base = c.id.ifEmpty { c.callId }
        val n = (seen[base] ?: 0) + 1
        seen[base] = n
        if (n == 1) base else "$base#$n"
    }
}

// ── The history ───────────────────────────────────────────────────────────

@Composable
private fun CallHistory(
    modifier: Modifier,
    vm: CallsViewModel,
    state: androidx.compose.foundation.lazy.LazyListState,
    shown: List<Call>?,
    followUps: Int,
    followUpsOnly: Boolean,
    selectedIds: Set<String>,
    latestCallback: Call?,
    callbacks: Map<String, CallBack>,
    anyMessenger: Boolean,
    channelFilter: String,
    wide: Boolean,
    callBusy: Boolean,
    readiness: CallReadiness,
    loadError: String?,
    refreshing: Boolean,
    restriction: CallingRestriction?,
    onDismissRestriction: () -> Unit,
    onStayConnected: () -> Unit,
    changed: CallBack?,
    caughtUp: Boolean,
) {
    val k = callsColors
    val groups = remember(shown) { dayGroups(shown.orEmpty()) }
    val gap = Modifier.padding(bottom = 8.dp)
    LazyColumn(modifier.fillMaxHeight(), state = state, contentPadding = PaddingValues(top = if (wide) 24.dp else 14.dp, bottom = 30.dp)) {
        item(key = "header", contentType = "header") {
            Column(Modifier.fillMaxWidth().padding(bottom = if (wide) 12.dp else 20.dp)) {
                Text(
                    "Calls", color = k.ink, fontSize = if (wide) 32.sp else 36.sp, fontWeight = FontWeight.ExtraBold,
                    lineHeight = if (wide) 40.sp else 43.sp, letterSpacing = if (wide) (-0.55).sp else (-1.2).sp,
                    modifier = Modifier.semantics { heading() },
                )
                Text(if (anyMessenger) "WhatsApp and Messenger voice calls" else "WhatsApp voice calls", color = k.sub, fontSize = 14.sp, lineHeight = 21.sp)
                Spacer(Modifier.height(if (wide) 12.dp else 15.dp))
                Row(
                    Modifier.fillMaxWidth().clip(RoundedCornerShape(if (wide) 11.dp else 14.dp)).background(k.tab).padding(if (wide) 4.dp else 3.dp),
                    horizontalArrangement = Arrangement.spacedBy(if (wide) 4.dp else 3.dp),
                ) {
                    Tab("All calls", !followUpsOnly, Modifier.weight(1f)) { vm.followUpsOnly.value = false }
                    Tab("Follow-ups", followUpsOnly, Modifier.weight(1f), count = followUps.takeIf { shown != null }, clear = caughtUp) { vm.followUpsOnly.value = true }
                }
                if (anyMessenger) {
                    Spacer(Modifier.height(if (wide) 12.dp else 15.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(if (wide) 8.dp else 5.dp)) {
                        listOf("all" to "All apps", WHATSAPP to "WhatsApp", MESSENGER to "Messenger").forEach { (id, label) ->
                            AppChip(id, label, selected = channelFilter == id, wide = wide) { vm.channelFilter.value = id }
                        }
                    }
                }
            }
        }
        restriction?.let { r ->
            item(key = "restricted", contentType = "banner") {
                Message("WhatsApp restricted calling on this number. ${restrictionText(r)}", error = true, gap, action = "Dismiss", onAction = onDismissRestriction)
            }
        }
        if (!readiness.ready) item(key = "readiness", contentType = "banner") { ReadinessCard(readiness, onStayConnected, gap) }
        if (loadError != null) {
            item(key = "load-error", contentType = "banner") {
                Message(
                    if (shown.isNullOrEmpty()) "Couldn’t load calls. $loadError" else "Couldn’t refresh the list. $loadError",
                    error = true, gap, action = if (refreshing) "Retrying…" else "Retry", onAction = vm::refresh,
                )
            }
        }
        item(key = "heading", contentType = "heading") {
            Row(Modifier.fillMaxWidth().padding(bottom = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(
                    if (followUpsOnly) "Follow-ups" else "Call history", color = k.ink, fontSize = 16.sp, fontWeight = FontWeight.Bold,
                    lineHeight = 22.sp, modifier = Modifier.weight(1f).semantics { heading() },
                )
                groups.firstOrNull()?.let { Text(it.label, color = k.sub, fontSize = 11.sp) }
            }
        }
        if (changed != null && !(caughtUp && changed.answered)) {
            item(key = "callback-result", contentType = "banner") {
                ResultBox(
                    if (changed.answered) "Callback answered" else "No answer on callback",
                    "${rowWho(changed.original)} ${if (changed.answered) "no longer needs follow-up." else "stays in Needs follow-up."}",
                    success = changed.answered, modifier = gap,
                )
            }
        }
        if (caughtUp) {
            item(key = "caught-up", contentType = "banner") {
                Column(Modifier.padding(bottom = 13.dp)) {
                    if (!followUpsOnly) GroupLabel("Needs follow-up", Modifier.padding(bottom = 6.dp))
                    CaughtUp(
                        if (changed?.answered == true) "The last callback was answered. No pending follow-ups in recent calls."
                        else "No pending follow-ups in recent calls.",
                    )
                }
            }
        }
        when {
            shown == null -> if (loadError == null) items(4) { Box(Modifier.padding(bottom = 8.dp).fillMaxWidth().height(75.dp).clip(RoundedCornerShape(15.dp)).background(k.card).semantics { contentDescription = "Loading calls" }) }
            shown.isEmpty() && !caughtUp -> item(key = "empty", contentType = "state") {
                Text(
                    if (followUpsOnly) "No follow-ups in this view." else "No calls in this view.",
                    color = k.sub, fontSize = 13.sp, textAlign = TextAlign.Center, modifier = Modifier.fillMaxWidth().padding(vertical = 32.dp),
                )
            }
            else -> itemsIndexed(groups, key = { i, g -> "group:$i:${g.label}" }, contentType = { _, _ -> "day" }) { index, g ->
                Column(Modifier.padding(top = if (index > 0) 18.dp else 0.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    if (index > 0) GroupLabel(g.label, Modifier.semantics { heading() })
                    val row: @Composable (Call, Boolean) -> Unit = { c, own ->
                        CallRow(
                            c, callbacks[c.callId], own = own, wide = wide, selected = c.callId in selectedIds,
                            canCallBack = vm.canCallBack(c), callBusy = callBusy,
                            onOpen = {
                                if (wide && c.callId == latestCallback?.callId) vm.dismissedCallback.value = null else vm.select(c)
                            },
                            onCallBack = { vm.askCallBack(c) },
                        )
                    }
                    if (g.pending.isNotEmpty()) Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        GroupLabel("Needs follow-up")
                        g.pending.forEach { row(it, true) }
                    }
                    if (g.answered.isNotEmpty()) Column {
                        GroupLabel("Answered calls", Modifier.padding(bottom = 6.dp))
                        RowGroup(g.answered, wide, row)
                    }
                    if (g.audioFailed.isNotEmpty()) RowGroup(g.audioFailed, wide, row)
                    if (g.other.isNotEmpty()) {
                        if (g.otherFolded) OtherCalls(g, wide, row) else RowGroup(g.other, wide, row)
                    }
                }
            }
        }
    }
}

@Composable
private fun GroupLabel(text: String, modifier: Modifier = Modifier) =
    Text(text, color = callsColors.sub, fontSize = 11.sp, fontWeight = FontWeight.Bold, lineHeight = 15.sp, modifier = modifier)

/** A rounded card of rows with a hairline between them (inset past the icon). */
@Composable
private fun RowGroup(rows: List<Call>, wide: Boolean, row: @Composable (Call, Boolean) -> Unit) {
    val k = callsColors
    val shape = RoundedCornerShape(if (wide) 13.dp else 15.dp)
    Column(Modifier.fillMaxWidth().clip(shape).border(1.dp, k.line, shape).background(k.card)) {
        rows.forEachIndexed { i, c ->
            if (i > 0) Box(Modifier.padding(start = 62.dp, end = 10.dp).fillMaxWidth().height(1.dp).background(k.hairline))
            row(c, false)
        }
    }
}

/** "Other calls (n)": folded away under the featured ones. */
@Composable
private fun OtherCalls(g: DayGroup, wide: Boolean, row: @Composable (Call, Boolean) -> Unit) {
    var open by rememberSaveable(g.label) { mutableStateOf(false) }
    Column {
        Row(
            Modifier.clickable(role = Role.Button, onClickLabel = if (open) "Hide other calls" else "Show other calls") { open = !open }
                .heightIn(min = 36.dp).padding(vertical = 5.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            CallGlyphIcon(CallGlyph.Chevron, Modifier.rotate(if (open) 90f else 0f))
            Spacer(Modifier.width(4.dp))
            Text("Other calls (${g.other.size})", color = callsColors.sub, fontSize = 11.sp)
        }
        if (open) Box(Modifier.padding(top = 6.dp)) { RowGroup(g.other, wide, row) }
    }
}

@Composable
private fun Tab(text: String, selected: Boolean, modifier: Modifier, count: Int? = null, clear: Boolean = false, onClick: () -> Unit) {
    val k = callsColors
    val dark = ke.co.bethanyhouse.neema.core.ui.theme.Neema.colors.isDark
    val press = remember { MutableInteractionSource() }
    val shape = RoundedCornerShape(11.dp)
    Row(
        modifier
            .touchCell(press, role = Role.Tab, onClickLabel = "Show $text") { onClick() }
            .semantics { this.selected = selected }
            .heightIn(min = 36.dp).clip(shape)
            .background(if (selected) (if (dark) k.active else k.bg) else Color.Transparent)
            .border(1.dp, if (selected && !dark) k.line else Color.Transparent, shape)
            .pressedOn(press).padding(horizontal = 5.dp),
        horizontalArrangement = Arrangement.Center, verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(text, color = if (selected) k.ink else k.sub, fontSize = 11.sp, fontWeight = FontWeight.Bold, maxLines = 1)
        if (count != null) {
            Spacer(Modifier.width(8.dp))
            Text(
                "$count", color = if (clear) k.positive else k.accent, fontSize = 10.sp, style = TabularNums, textAlign = TextAlign.Center,
                modifier = Modifier.clip(RoundedCornerShape(20.dp)).background(if (clear) k.positiveFill else k.accentFill)
                    .widthIn(min = 23.dp).padding(horizontal = 5.dp, vertical = 1.dp),
            )
        }
    }
}

/** One app filter: "All apps" / WhatsApp / Messenger, with the app's badge. */
@Composable
private fun AppChip(id: String, label: String, selected: Boolean, wide: Boolean, onClick: () -> Unit) {
    val k = callsColors
    val press = remember { MutableInteractionSource() }
    Row(
        Modifier.touchCell(press, role = Role.Tab, onClickLabel = "Show $label calls") { onClick() }
            .semantics { this.selected = selected }
            .heightIn(min = if (wide) 31.dp else 36.dp).clip(RoundedCornerShape(20.dp))
            .background(if (selected) k.active else Color.Transparent).pressedOn(press).padding(horizontal = 9.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (id == "all") Text(label, color = if (selected) k.ink else k.sub, fontSize = 11.sp, fontWeight = FontWeight.Bold)
        else ChannelBadge(id, color = if (selected) k.ink else k.sub, fontSize = 11.sp, bold = true)
    }
}

/** The app a call was on, its glyph and name (CallsView.tsx ChannelBadge). */
@Composable
private fun ChannelBadge(channel: String?, color: Color = callsColors.sub, fontSize: TextUnit = 11.sp, bold: Boolean = false) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        ChannelGlyph(channel, 14.dp, waTint = ChannelColors.WhatsApp)
        Spacer(Modifier.width(5.dp))
        Text(channelLabel(channel), color = color, fontSize = fontSize, fontWeight = if (bold) FontWeight.Bold else FontWeight.Normal, maxLines = 1)
    }
}

/** The history's message line (`.message`): a note, or an error with one action. */
@Composable
private fun Message(text: String, error: Boolean, modifier: Modifier = Modifier, action: String? = null, onAction: () -> Unit = {}) {
    val k = callsColors
    Row(
        modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(if (error) k.dangerFill else k.accentFill)
            .padding(start = 12.dp, end = 6.dp, top = 4.dp, bottom = 4.dp)
            .semantics { liveRegion = LiveRegionMode.Polite },
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(text, color = if (error) k.danger else k.accent, fontSize = 11.sp, lineHeight = 16.sp, modifier = Modifier.weight(1f).padding(vertical = 5.dp))
        if (action != null) Text(
            action, color = if (error) k.danger else k.accent, fontSize = 11.sp, fontWeight = FontWeight.Bold, textDecoration = TextDecoration.Underline,
            modifier = Modifier.clickable(role = Role.Button, onClick = onAction).minimumInteractiveComponentSize().padding(horizontal = 6.dp),
        )
    }
}

/** "Callback answered" / "No answer on callback" (`.result`). */
@Composable
private fun ResultBox(title: String, body: String, success: Boolean, modifier: Modifier = Modifier) {
    val k = callsColors
    Column(
        modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(if (success) k.positiveFill else k.accentFill)
            .padding(horizontal = 12.dp, vertical = 9.dp).semantics(mergeDescendants = true) { liveRegion = LiveRegionMode.Polite },
    ) {
        Text(title, color = if (success) k.positive else k.accent, fontSize = 11.sp, fontWeight = FontWeight.ExtraBold)
        Text(body, color = k.sub, fontSize = 11.sp, lineHeight = 16.sp, modifier = Modifier.padding(top = 2.dp))
    }
}

/** "All caught up": no follow-up is owed. */
@Composable
private fun CaughtUp(message: String) {
    val k = callsColors
    Row(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(k.positiveFill).padding(13.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.size(37.dp).clip(CircleShape).background(k.bg), contentAlignment = Alignment.Center) {
            Icon(Icons.Filled.Check, null, tint = k.positive, modifier = Modifier.size(18.dp))
        }
        Spacer(Modifier.width(12.dp))
        Column {
            Text("All caught up", color = k.positive, fontSize = 15.sp, fontWeight = FontWeight.ExtraBold)
            Text(message, color = k.sub, fontSize = 11.sp, lineHeight = 16.sp)
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun CallRow(
    c: Call,
    callback: CallBack?,
    own: Boolean,
    wide: Boolean,
    selected: Boolean,
    canCallBack: Boolean,
    callBusy: Boolean,
    onOpen: () -> Unit,
    onCallBack: () -> Unit,
) {
    val k = callsColors
    val v = callRowView(c, callback)
    val who = rowWho(c)
    val app = channelLabel(c.channel)
    val time = Fmt.time(c.startedAt)
    val shape = RoundedCornerShape(if (wide) 13.dp else 15.dp)
    val toneInk = when (v.tone) { RowTone.Missed -> k.danger; RowTone.Answered -> k.positive; RowTone.Other -> k.sub }
    Row(
        Modifier.fillMaxWidth()
            .then(if (own) Modifier.clip(shape).border(1.dp, k.dangerLine, shape).background(k.dangerFill) else Modifier)
            .background(if (selected) k.active else Color.Transparent)
            .heightIn(min = if (wide) 72.dp else 81.dp)
            .padding(horizontal = if (wide) 7.dp else 10.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Row(
            Modifier.weight(1f).clip(RoundedCornerShape(10.dp))
                .clickable(onClickLabel = "Details") { onOpen() }
                .semantics(mergeDescendants = true) {
                    this.selected = selected
                    contentDescription = "$who, ${v.label}, details, $app"
                },
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(
                Modifier.size(42.dp).clip(RoundedCornerShape(13.dp)).background(
                    when (v.tone) { RowTone.Missed -> k.dangerIcon; RowTone.Answered -> k.positiveFill; RowTone.Other -> k.active },
                ),
                contentAlignment = Alignment.Center,
            ) {
                when (v.glyph) {
                    RowGlyph.Missed -> CallGlyphIcon(CallGlyph.Missed)
                    RowGlyph.Incoming -> CallGlyphIcon(CallGlyph.Incoming)
                    RowGlyph.Phone -> CallGlyphIcon(CallGlyph.Phone)
                    // The phone shows the plain handset; the tablet the Figma's answered-callback one.
                    RowGlyph.Returned -> CallGlyphIcon(if (wide) CallGlyph.Returned else CallGlyph.Phone)
                }
            }
            Spacer(Modifier.width(if (wide) 6.dp else 10.dp))
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(1.dp)) {
                Text(who, color = k.ink, fontSize = 16.sp, fontWeight = FontWeight.Bold, lineHeight = 22.sp, letterSpacing = (-0.18).sp,
                    maxLines = 1, overflow = TextOverflow.Ellipsis)
                Text(
                    buildAnnotatedString {
                        withStyle(SpanStyle(color = toneInk, fontWeight = FontWeight.Bold)) {
                            append(v.label)
                            v.retry?.let { append(" · ${Fmt.time(it.attempt.startedAt)}") }
                            Unit
                        }
                        fmtCallDuration(c.duration).takeIf { it.isNotEmpty() }?.let { append(" · $it") }
                        agentFirst(c.agentName)?.let { append(" · $it") }
                    },
                    color = k.sub, fontSize = 11.sp, lineHeight = 15.sp, maxLines = 2, overflow = TextOverflow.Ellipsis,
                )
                FlowRow(horizontalArrangement = Arrangement.spacedBy(4.dp), verticalArrangement = Arrangement.Center) {
                    ChannelBadge(c.channel)
                    val meta = listOfNotNull(
                        v.original?.let { "· Originally missed at ${Fmt.time(it.startedAt)}" },
                        if (c.hasVoicemail) VOICEMAIL else null,
                        if (!c.summary.isNullOrEmpty()) "· Summary" else if (c.hasRecording) "· Recorded" else null,
                    )
                    meta.forEach { Text(it, color = k.sub, fontSize = 11.sp, lineHeight = 15.sp) }
                }
            }
        }
        Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(2.dp)) {
            if (time.isNotEmpty()) {
                Text(if (v.retry != null) "Missed at $time" else time, color = k.sub, fontSize = 10.5.sp, style = TabularNums, maxLines = 1)
            }
            if (canCallBack) {
                val press = remember { MutableInteractionSource() }
                val label = "${if (v.retry != null) "Retry call to" else "Call back"} $who on $app"
                if (c.followUpOpen) {
                    Row(
                        Modifier.touchCell(press, enabled = !callBusy, role = Role.Button, onClick = onCallBack)
                            .semantics(mergeDescendants = true) { contentDescription = label }
                            .alpha(if (callBusy) 0.5f else 1f)
                            .heightIn(min = if (wide) 32.dp else 44.dp).clip(RoundedCornerShape(if (wide) 11.dp else 12.dp))
                            .background(k.accentFill).pressedOn(press).padding(horizontal = 8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        CallGlyphIcon(CallGlyph.Callback)
                        Spacer(Modifier.width(5.dp))
                        Text(if (v.retry != null) "Retry call" else "Call back", color = k.accent, fontSize = 11.sp, fontWeight = FontWeight.Bold, maxLines = 1)
                    }
                } else {
                    Box(
                        Modifier.touchCell(press, enabled = !callBusy, role = Role.Button, onClick = onCallBack)
                            .semantics { contentDescription = label }
                            .alpha(if (callBusy) 0.5f else 1f)
                            .then(if (wide) Modifier.width(34.dp).height(30.dp).clip(RoundedCornerShape(10.dp)) else Modifier.size(44.dp).clip(CircleShape))
                            .background(k.tab).pressedOn(press),
                        contentAlignment = Alignment.Center,
                    ) { CallGlyphIcon(CallGlyph.Phone) }
                }
            }
        }
    }
}

// ── The details ───────────────────────────────────────────────────────────

/**
 * One call's details (CallsView.tsx CallDetail): back / close, the follow-up
 * tag, who, the app and outcome, Call back · Open chat, Mark follow-up done,
 * the recording & notes and the timeline. [recent]: the tablet's latest
 * answered callback, shown above the open call.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun CallDetail(
    dash: DashboardViewModel,
    vm: CallsViewModel,
    c: Call,
    recent: Boolean,
    wide: Boolean,
    callBusy: Boolean,
    transcript: TranscriptUi?,
) {
    val k = callsColors
    val who = rowWho(c)
    val app = channelLabel(c.channel)
    val doneBusy by vm.doneBusy.collectAsStateWithLifecycle()
    val channelsNow by vm.channels.collectAsStateWithLifecycle()
    val canCall = remember(c, channelsNow) { vm.canCallBack(c) }
    val canChat = callBackHandle(c).isNotEmpty() || !c.conversationId.isNullOrEmpty()
    val notes = hasCallNotes(c)
    if (!recent && notes) LaunchedEffect(c.callId) { vm.openTranscript(c.callId) }
    val (badge, positive) = statusBadge(c)
    Column(
        Modifier.fillMaxWidth()
            .then(if (recent) Modifier.padding(bottom = 18.dp) else Modifier)
            .semantics { contentDescription = if (recent) "Recent callback, $who" else "Call details, $who" },
        verticalArrangement = Arrangement.spacedBy(if (recent) 10.dp else 12.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            val press = remember { MutableInteractionSource() }
            Row(
                Modifier.touchCell(press, role = Role.Button, onClickLabel = if (!wide) "Back to all calls" else if (recent) "Close recent callback" else "Close call details") {
                    if (recent) vm.dismissedCallback.value = c.callId else vm.select(null)
                },
                verticalAlignment = Alignment.CenterVertically,
            ) {
                CallGlyphIcon(CallGlyph.Back)
                Spacer(Modifier.width(6.dp))
                Text(if (wide) "Close" else "All calls", color = k.sub, fontSize = 11.sp, fontWeight = FontWeight.Bold)
            }
            Spacer(Modifier.weight(1f))
            if (c.followUpOpen) Text(
                "Follow-up open", color = k.danger, fontSize = 11.sp,
                modifier = Modifier.clip(RoundedCornerShape(20.dp)).background(k.dangerFill).padding(horizontal = 8.dp, vertical = 3.dp),
            )
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            val size = if (wide) 52.dp else 58.dp
            Box(Modifier.size(size).clip(CircleShape).background(k.active), contentAlignment = Alignment.Center) {
                val initials = initialsOf(who)
                // A bare number has no initials: a handset, as the call card shows.
                if (initials.isEmpty() || initials.first().isDigit()) CallGlyphIcon(CallGlyph.Phone, tint = k.ink)
                else Text(initials, color = k.ink, fontWeight = FontWeight.Bold, fontSize = with(LocalDensity.current) { 16.dp.toSp() })
            }
            Spacer(Modifier.width(13.dp))
            Column {
                Text(
                    who, color = k.ink, fontSize = if (recent) 24.sp else 28.sp, fontWeight = FontWeight.ExtraBold, letterSpacing = (-0.7).sp,
                    lineHeight = if (recent) 29.sp else 34.sp, modifier = Modifier.semantics { heading() },
                )
                val sub = if (!c.name.isNullOrBlank() && !c.waId.isNullOrEmpty()) Fmt.formatPhone(c.waId) else if (wide) "$app contact" else null
                sub?.let { Text(it, color = k.sub, fontSize = 12.sp) }
            }
        }
        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            ChannelBadge(c.channel, fontSize = 12.sp)
            Row(
                Modifier.clip(RoundedCornerShape(20.dp)).background(if (positive) k.positiveFill else k.active).padding(horizontal = 7.dp, vertical = 2.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                // The tablet's workspace drops the arrow (CallsView.module.css).
                if (!wide) {
                    Icon(callRowWords(c).icon, null, tint = if (positive) k.positive else k.sub, modifier = Modifier.size(13.dp))
                    Spacer(Modifier.width(4.dp))
                }
                Text(badge, color = if (positive) k.positive else k.sub, fontSize = 12.sp, fontWeight = FontWeight.Bold)
            }
            fmtCallDuration(c.duration).takeIf { it.isNotEmpty() }?.let { Text("· $it", color = k.sub, fontSize = 12.sp) }
            if (c.hasVoicemail) Text(VOICEMAIL, color = k.sub, fontSize = 12.sp)
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (canCall) DetailButton(
                if (callBusy) "On a call" else "Call back", CallGlyph.DetailPhone, primary = true, enabled = !callBusy, wide = wide,
                modifier = Modifier.weight(1f),
            ) { vm.askCallBack(c) }
            if (canChat) DetailButton(
                if (c.hasVoicemail) "Open chat to listen" else "Open chat", CallGlyph.Chat, primary = false, wide = wide,
                modifier = Modifier.weight(1f),
            ) { vm.openChat(c) }
        }
        if (c.followUpOpen) {
            val busy = c.callId in doneBusy
            Text(
                if (busy) "Saving…" else "Mark follow-up done", color = k.accent, fontSize = 12.sp, textDecoration = TextDecoration.Underline,
                modifier = Modifier.clickable(enabled = !busy, role = Role.Button) { vm.markFollowUpDone(c) }.heightIn(min = 38.dp)
                    .wrapContentHeight(Alignment.CenterVertically).padding(horizontal = 8.dp),
            )
        }
        Column(Modifier.padding(top = if (recent) 0.dp else 8.dp)) {
            SectionTitle("Recording & notes", Modifier.padding(bottom = 7.dp))
            when {
                notes && !recent && transcript?.callId == c.callId -> Notes(transcript, c, vm, canChat)
                notes && !recent -> Text("Loading recording…", color = k.sub, fontSize = 13.sp)
                notes -> Text(c.summary?.takeIf { it.isNotBlank() } ?: noRecordingLine(c), color = k.sub, fontSize = 13.sp, lineHeight = 19.sp)
                else -> Text(noRecordingLine(c), color = k.sub, fontSize = 13.sp, lineHeight = 19.sp)
            }
        }
        Column(Modifier.padding(top = if (recent) 0.dp else 8.dp)) {
            Row(Modifier.padding(bottom = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                SectionTitle("Timeline", Modifier.weight(1f))
                Text(Fmt.dayLabel(c.startedAt), color = k.sub, fontSize = 11.sp)
            }
            Timeline(c)
        }
        if (recent) Box(Modifier.fillMaxWidth().height(1.dp).background(k.line))
    }
}

@Composable
private fun SectionTitle(text: String, modifier: Modifier = Modifier) = Text(
    text, color = callsColors.ink, fontSize = 16.sp, fontWeight = FontWeight.Bold, lineHeight = 22.sp, letterSpacing = (-0.18).sp,
    modifier = modifier.semantics { heading() },
)

@Composable
private fun DetailButton(
    text: String, glyph: CallGlyph, primary: Boolean, wide: Boolean, modifier: Modifier = Modifier, enabled: Boolean = true, onClick: () -> Unit,
) {
    val k = callsColors
    val press = remember { MutableInteractionSource() }
    Row(
        modifier.touchCell(press, enabled = enabled, role = Role.Button, onClick = onClick)
            .alpha(if (enabled) 1f else 0.5f)
            .heightIn(min = if (wide) 40.dp else 44.dp).clip(RoundedCornerShape(13.dp))
            .background(if (primary) k.button else k.card).pressedOn(press).padding(horizontal = 7.dp, vertical = 4.dp),
        horizontalArrangement = Arrangement.Center, verticalAlignment = Alignment.CenterVertically,
    ) {
        CallGlyphIcon(glyph, tint = if (primary) k.buttonInk else null)
        Spacer(Modifier.width(6.dp))
        Text(text, color = if (primary) k.buttonInk else k.ink, fontSize = 11.sp, fontWeight = FontWeight.Bold, maxLines = 1)
    }
}

/** Rang → answered by → ended, with the waits and the talk time. */
@Composable
private fun Timeline(c: Call) {
    val k = callsColors
    val steps = remember(c) { timelineSteps(c) }
    Column(verticalArrangement = Arrangement.spacedBy(5.dp)) {
        steps.forEach { s ->
            Row(verticalAlignment = Alignment.Top) {
                Box(
                    Modifier.padding(top = 7.dp).size(6.dp).clip(CircleShape).background(
                        when (s.tone) { StepTone.Information -> k.information; StepTone.Positive -> k.positive; StepTone.Danger -> k.danger },
                    ),
                )
                Spacer(Modifier.width(12.dp))
                Text(s.label, color = k.sub, fontSize = 13.sp, modifier = Modifier.weight(1f))
                s.at?.let {
                    Spacer(Modifier.width(12.dp))
                    Text(Fmt.time(it), color = k.sub, fontSize = 10.sp, style = TabularNums, modifier = Modifier.padding(top = 2.dp))
                }
            }
        }
    }
}

/**
 * The recording & notes (CallsView.tsx CallTranscript): Play recording, the
 * full transcript by speaker, the summary, next step and facts, the suggested
 * follow-up with "Use as reply", and transcription on demand.
 */
@Composable
private fun Notes(t: TranscriptUi, c: Call, vm: CallsViewModel, canChat: Boolean) {
    val k = callsColors
    val data = t.data
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        if (data == null) {
            val err = t.loadErr
            if (err == null) Text("Loading recording…", color = k.sub, fontSize = 13.sp)
            else Message("Couldn’t load recording details. $err", error = true, action = "Retry", onAction = vm::retryTranscript)
            return@Column
        }
        val state = transcriptState(data)
        val url = data.recordingUrl?.takeIf { data.hasRecording && it.isNotEmpty() }?.let(::recordingUrl)
        var playing by rememberSaveable(c.callId) { mutableStateOf(false) }
        if (url != null) {
            if (playing) RecordingPlayer(url)
            else {
                val press = remember { MutableInteractionSource() }
                Row(
                    Modifier.fillMaxWidth().touchCell(press, role = Role.Button) { playing = true }
                        .clip(RoundedCornerShape(15.dp)).background(k.card).pressedOn(press).padding(horizontal = 12.dp, vertical = 9.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Box(Modifier.size(36.dp).clip(CircleShape).background(k.active), contentAlignment = Alignment.Center) { CallGlyphIcon(CallGlyph.Play) }
                    Spacer(Modifier.width(10.dp))
                    Column(Modifier.weight(1f)) {
                        Text("Play recording", color = k.ink, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                        fmtCallDuration(c.duration).takeIf { it.isNotEmpty() }?.let { Text(it, color = k.sub, fontSize = 11.sp) }
                    }
                    CallGlyphIcon(CallGlyph.Wave)
                }
            }
        }
        data.transcript?.takeIf { it.isNotEmpty() }?.let { text ->
            Column {
                Row(
                    Modifier.fillMaxWidth().clickable(role = Role.Button) { vm.toggleFull() }.heightIn(min = 34.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        "${if (t.showFull) "Hide" else "Show"} full transcript" + (data.language?.takeIf { it.isNotEmpty() }?.let { " · $it" } ?: ""),
                        color = k.ink, fontSize = 11.sp, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f),
                    )
                    CallGlyphIcon(CallGlyph.Chevron, Modifier.rotate(if (t.showFull) 90f else 0f))
                }
                if (t.showFull) {
                    val turns = remember(text) { transcriptTurns(text) }
                    if (turns == null) Text(text, color = k.sub, fontSize = 13.sp, lineHeight = 19.sp, modifier = Modifier.padding(bottom = 8.dp))
                    else Column(Modifier.padding(bottom = 8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        turns.forEach { (who, said) ->
                            Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).background(k.card).padding(horizontal = 10.dp, vertical = 6.dp)) {
                                Text(who, color = k.ink, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                                Text(said, color = k.sub, fontSize = 13.sp, lineHeight = 19.sp)
                            }
                        }
                    }
                }
                Box(Modifier.fillMaxWidth().height(1.dp).background(k.hairline))
            }
        }
        val insights = data.insights ?: c.insights
        val summary = data.summary?.takeIf { it.isNotBlank() } ?: c.summary?.takeIf { it.isNotBlank() }
        val prices = remember(data, c) { callPrices(data.insightsRaw).ifEmpty { callPrices(c.insightsRaw) } }
        if (summary != null || insights != null) {
            summary?.let { NoteBlock("Call summary") { Text(it, color = k.sub, fontSize = 13.sp, lineHeight = 19.sp) } }
            insights?.nextAction?.let { NoteBlock("Next step", accent = true) { Text(it, color = k.sub, fontSize = 13.sp, lineHeight = 19.sp) } }
            listOf("Products" to insights?.products, "Prices mentioned" to prices, "Objections" to insights?.objections, "Commitments" to insights?.commitments)
                .forEach { (title, items) ->
                    if (!items.isNullOrEmpty()) NoteBlock(title) { items.forEach { Text("•  $it", color = k.sub, fontSize = 13.sp, lineHeight = 19.sp) } }
                }
            insights?.followUpMessage?.trim()?.takeIf { it.isNotEmpty() }?.let { followUp ->
                Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(15.dp)).background(k.card).padding(horizontal = 12.dp, vertical = 10.dp)) {
                    Text("Suggested follow-up", color = k.ink, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                    Text(followUp, color = k.sub, fontSize = 13.sp, lineHeight = 19.sp)
                    if (canChat) {
                        Row(
                            Modifier.clickable(role = Role.Button) { vm.openChat(c, followUp) }.heightIn(min = 34.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            CallGlyphIcon(CallGlyph.Reply)
                            Spacer(Modifier.width(6.dp))
                            Text("Use as reply", color = k.accent, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                        }
                        Text("Opens the chat with it in the reply box. Nothing is sent.", color = k.sub, fontSize = 11.sp)
                    }
                }
            }
        }
        if (state == "queued" || state == "processing") Text("Transcribing recording…", color = k.sub, fontSize = 13.sp)
        if (state == "recorded" || state == "failed") {
            Message(
                if (state == "failed") "Transcription failed${transcriptFailureText(data)?.let { " · $it" } ?: ""}." else "Recording saved.",
                error = state == "failed",
                action = if (t.busy) "Starting…" else if (state == "failed") "Retry" else "Transcribe & summarise",
                onAction = { if (!t.busy) vm.runTranscribe() },
            )
        }
        if ((state == "none" || state.isEmpty()) && !data.hasRecording) Text("No recording was captured for this call.", color = k.sub, fontSize = 13.sp)
        if (data.hasRecording && url == null) Text("The recording couldn’t be loaded.", color = k.sub, fontSize = 13.sp)
        t.err?.let { Message(it, error = true) }
    }
}

@Composable
private fun NoteBlock(title: String, accent: Boolean = false, content: @Composable ColumnScope.() -> Unit) {
    Column {
        Text(title, color = if (accent) callsColors.accent else callsColors.ink, fontSize = 11.sp, fontWeight = FontWeight.Bold,
            modifier = Modifier.padding(bottom = 2.dp))
        content()
    }
}

/**
 * The customer under the call (CallsView.tsx CustomerPanel): "Customer · name",
 * opening to their full panel (profile, lead score, orders). The tablet shows
 * who they are under it while it is closed.
 */
@Composable
private fun CustomerSection(dash: DashboardViewModel, vm: CallsViewModel, c: Call, wide: Boolean) {
    val k = callsColors
    val messenger = channelOf(c.channel) == MESSENGER
    val handle = callHandle(c)
    if (handle.isEmpty()) return
    val who = rowWho(c)
    // A synthetic conversation handle is enough — the panel fetches the real CRM profile by wa_id itself.
    val conv = remember(c.callId, handle, c.name) {
        Conversation(
            id = "call:${c.callId}", waId = if (messenger) null else handle, externalId = handle, channel = if (messenger) MESSENGER else WHATSAPP,
            name = c.name, lastMessageAt = c.startedAt,
        )
    }
    var open by rememberSaveable(c.callId) { mutableStateOf(false) }
    Column(Modifier.padding(top = 20.dp)) {
        Box(Modifier.fillMaxWidth().height(1.dp).background(k.line))
        Row(
            Modifier.fillMaxWidth().clickable(role = Role.Button, onClickLabel = if (open) "Hide customer" else "Show customer") { open = !open }
                .heightIn(min = 40.dp).padding(vertical = if (wide) 8.dp else 14.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            if (wide) Text("CUSTOMER", color = k.sub, fontSize = 11.sp, modifier = Modifier.weight(1f))
            else Column(Modifier.weight(1f)) {
                Text("Customer", color = k.ink, fontSize = 13.sp, fontWeight = FontWeight.Bold)
                Text(who, color = k.sub, fontSize = 11.sp)
            }
            CallGlyphIcon(CallGlyph.Chevron, Modifier.rotate(if (open) 90f else 0f))
        }
        if (open) {
            Box(Modifier.fillMaxWidth().height(560.dp).clip(RoundedCornerShape(13.dp)).background(ke.co.bethanyhouse.neema.core.ui.theme.Neema.colors.bg2)) {
                CustomerPanel(
                    dash = dash, conversation = conv, onClose = { open = false },
                    onOpenIdentity = { _, externalId -> dash.openConversationFor(externalId) },
                    onNameChange = { _, _ -> vm.load() },
                    modifier = Modifier.fillMaxSize(),
                )
            }
        } else if (wide) {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Box(Modifier.size(40.dp).clip(CircleShape).background(Palette.Call.Avatars[avatarIndex(who)]), contentAlignment = Alignment.Center) {
                        Text(initialsOf(who).ifEmpty { "?" }, color = Color.White, fontWeight = FontWeight.Medium, fontSize = with(LocalDensity.current) { 13.dp.toSp() })
                    }
                    Spacer(Modifier.width(10.dp))
                    Column {
                        Text(who, color = k.ink, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                        Text("${channelLabel(c.channel)} profile", color = k.sub, fontSize = 11.sp)
                        if (!messenger && !c.waId.isNullOrEmpty()) Text(Fmt.formatPhone(c.waId), color = k.sub, fontSize = 11.sp)
                    }
                }
                ChannelBadge(c.channel, fontSize = 12.sp)
            }
        }
    }
}

/** "Call {who}?" — a call back asks first (CallsView.tsx callbackDialog). */
@Composable
private fun CallbackDialog(c: Call, wide: Boolean, callBusy: Boolean, onCancel: () -> Unit, onConfirm: () -> Unit) {
    val k = callsColors
    val app = channelLabel(c.channel)
    Dialog(onDismissRequest = onCancel) {
        Column(
            Modifier.widthIn(max = if (wide) 368.dp else 352.dp).fillMaxWidth().clip(RoundedCornerShape(22.dp))
                .border(1.dp, k.line, RoundedCornerShape(22.dp)).background(k.bg)
                .padding(start = 24.dp, end = 24.dp, top = 23.dp, bottom = 25.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(if (wide) 12.dp else 7.dp),
        ) {
            if (!wide) Box(
                Modifier.padding(bottom = 5.dp).size(46.dp).clip(RoundedCornerShape(16.dp)).background(k.accentFill),
                contentAlignment = Alignment.Center,
            ) { CallGlyphIcon(CallGlyph.Callback) }
            Text((if (wide) "Callback" else app).uppercase(), color = k.accent, fontSize = 11.sp, fontWeight = FontWeight.ExtraBold)
            Text("Call ${rowWho(c)}?", color = k.ink, fontSize = 20.sp, lineHeight = 26.sp, fontWeight = FontWeight.ExtraBold,
                textAlign = TextAlign.Center, modifier = Modifier.semantics { heading() })
            Text("Start a voice call on $app.", color = k.sub, fontSize = 13.sp, textAlign = TextAlign.Center)
            val cancel: @Composable (Modifier) -> Unit = { m ->
                val press = remember { MutableInteractionSource() }
                Box(
                    m.touchCell(press, role = Role.Button, onClick = onCancel).heightIn(min = if (wide) 34.dp else 44.dp)
                        .clip(RoundedCornerShape(13.dp)).background(if (wide) Color.Transparent else k.card).pressedOn(press),
                    contentAlignment = Alignment.Center,
                ) { Text("Cancel", color = if (wide) k.sub else k.ink, fontSize = 14.sp, fontWeight = FontWeight.Bold) }
            }
            val call: @Composable (Modifier) -> Unit = { m ->
                val press = remember { MutableInteractionSource() }
                Box(
                    m.touchCell(press, enabled = !callBusy, role = Role.Button, onClick = onConfirm).alpha(if (callBusy) 0.5f else 1f)
                        .heightIn(min = if (wide) 38.dp else 44.dp).clip(RoundedCornerShape(13.dp)).background(k.button).pressedOn(press),
                    contentAlignment = Alignment.Center,
                ) { Text("Call back", color = k.buttonInk, fontSize = 14.sp, fontWeight = FontWeight.Bold) }
            }
            if (wide) Column(Modifier.fillMaxWidth()) { call(Modifier.fillMaxWidth()); cancel(Modifier.fillMaxWidth()) }
            else Row(Modifier.fillMaxWidth().padding(top = 15.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                cancel(Modifier.weight(1f)); call(Modifier.weight(1f))
            }
        }
    }
}

/**
 * Play / pause + scrubber for the call recording (ExoPlayer). The player is
 * only built on the first tap of Play, so opening a call costs nothing.
 */
@Composable
private fun RecordingPlayer(url: String) {
    val ctx = LocalContext.current
    var player by remember(url) { mutableStateOf<ExoPlayer?>(null) }
    var playing by remember { mutableStateOf(false) }
    var buffering by remember { mutableStateOf(false) }
    var failed by remember { mutableStateOf(false) }
    // Where playback was: a rotation (which releases the player) resumes there on the next Play.
    var pos by rememberSaveable(url) { mutableLongStateOf(0L) }
    var dur by rememberSaveable(url) { mutableLongStateOf(0L) }
    var scrub by remember { mutableFloatStateOf(-1f) }
    val p = player
    DisposableEffect(p) {
        if (p == null) return@DisposableEffect onDispose {}
        val l = object : Player.Listener {
            override fun onIsPlayingChanged(isPlaying: Boolean) { playing = isPlaying }
            override fun onPlaybackStateChanged(state: Int) {
                buffering = state == Player.STATE_BUFFERING
                if (state == Player.STATE_READY) dur = p.duration.coerceAtLeast(0)
                if (state == Player.STATE_ENDED) { p.pause(); p.seekTo(0) }
            }
            override fun onPlayerError(error: androidx.media3.common.PlaybackException) { failed = true }
        }
        p.addListener(l)
        onDispose { p.removeListener(l); p.release() }
    }
    LaunchedEffect(p, playing) {
        if (p == null) return@LaunchedEffect
        while (isActive && playing) { pos = p.currentPosition; delay(250) }
        pos = p.currentPosition
    }
    if (failed) {
        Message("Couldn’t play the recording.", error = true)
        return
    }
    val k = callsColors
    Row(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(15.dp)).background(k.card).padding(horizontal = 8.dp, vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        val press = remember { MutableInteractionSource() }
        Box(
            Modifier.touchCell(press, role = Role.Button) {
                val cur = player ?: runCatching {
                    ExoPlayer.Builder(ctx).build().apply { setMediaItem(MediaItem.fromUri(url)); if (pos > 0) seekTo(pos); prepare() }
                }.getOrElse { failed = true; null }.also { player = it }
                if (cur != null) { if (playing) cur.pause() else cur.play() }
            }.size(36.dp).clip(CircleShape).background(k.active).pressedOn(press),
            contentAlignment = Alignment.Center,
        ) {
            if (buffering) CircularProgressIndicator(Modifier.size(14.dp), color = k.information, strokeWidth = 2.dp)
            else Icon(if (playing) Icons.Filled.Pause else Icons.Filled.PlayArrow, if (playing) "Pause" else "Play recording", tint = k.information, modifier = Modifier.size(18.dp))
        }
        Slider(
            value = if (scrub >= 0f) scrub else if (dur > 0) pos.toFloat() / dur else 0f,
            onValueChange = { scrub = it },
            onValueChangeFinished = { if (dur > 0) { player?.seekTo((scrub * dur).toLong()); pos = (scrub * dur).toLong() }; scrub = -1f },
            colors = SliderDefaults.colors(thumbColor = k.information, activeTrackColor = k.information, inactiveTrackColor = k.line),
            modifier = Modifier.weight(1f).padding(horizontal = 8.dp).heightIn(max = 32.dp),
        )
        Text(if (dur > 0) "${fmtMs(pos)} / ${fmtMs(dur)}" else fmtMs(pos), color = k.sub, fontSize = 11.sp, style = TabularNums, maxLines = 1)
    }
}

private fun fmtMs(ms: Long): String { val s = (ms / 1000).toInt(); return "${s / 60}:${(s % 60).toString().padStart(2, '0')}" }

/**
 * Why a call might not ring this phone like the web's take-over card, and the
 * one tap that fixes it, most fundamental first: notifications off (nothing
 * rings in the background), "Stay connected in background" off (nothing hears
 * the call while Neema is closed), battery optimisation on (Android — Samsung
 * above all — cuts that connection after a while), or, on Android 14+,
 * full-screen notifications not allowed. Drawn as the Figma's "Call
 * notifications" card.
 */
@Composable
private fun ReadinessCard(r: CallReadiness, onStayConnected: () -> Unit, modifier: Modifier = Modifier) {
    val ctx = LocalContext.current
    val k = callsColors
    val (title, body, button) = when (r.missing) {
        CallReadiness.Missing.Notifications -> Triple(
            "Calls can't ring in the background",
            "Turn on notifications so a WhatsApp call rings this phone when Neema isn't open.",
            "Turn on",
        )
        CallReadiness.Missing.Background -> Triple(
            "Calls only ring while Neema is open",
            "Turn on \"Stay connected in background\" so a call rings this phone even when the app is closed.",
            "Turn on",
        )
        CallReadiness.Missing.Battery -> Triple(
            "Battery saving can stop calls ringing",
            "Let Neema run in the background (Battery → Unrestricted) so a call still rings after the app has been closed for a while.",
            "Allow",
        )
        else -> Triple(
            "Let calls take over the lock screen",
            "Allow full-screen notifications so a ringing WhatsApp call wakes the phone, the way the dashboard takes over when it rings.",
            "Allow",
        )
    }
    fun open() {
        val appInfo = Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:${ctx.packageName}"))
        when (r.missing) {
            CallReadiness.Missing.Background -> onStayConnected()
            CallReadiness.Missing.Battery -> openFirst(ctx, batterySettings(ctx))
            CallReadiness.Missing.Notifications -> openFirst(ctx, listOf(notificationSettings(ctx), appInfo))
            else -> openFirst(ctx, listOf(fullScreenIntentSettings(ctx), notificationSettings(ctx), appInfo))
        }
    }
    Row(
        modifier.fillMaxWidth().clip(RoundedCornerShape(15.dp)).background(k.card).padding(start = 14.dp, end = 14.dp, top = 10.dp, bottom = 5.dp),
        verticalAlignment = Alignment.Top,
    ) {
        CallGlyphIcon(CallGlyph.Notification, Modifier.padding(top = 5.dp))
        Spacer(Modifier.width(12.dp))
        Column(Modifier.weight(1f)) {
            Text(title, color = k.ink, fontSize = 11.sp, fontWeight = FontWeight.Bold, lineHeight = 16.sp)
            Text(body, color = k.sub, fontSize = 11.sp, lineHeight = 16.sp)
            Text(
                button, color = k.accent, fontSize = 11.sp, fontWeight = FontWeight.Bold,
                modifier = Modifier.align(Alignment.End).clickable(role = Role.Button) { open() }.minimumInteractiveComponentSize().padding(horizontal = 7.dp),
            )
        }
    }
}

/** What the details pane shows next, and whether the app (not the agent) chose it. */
internal data class DetailsPick(val select: String?, val autoPicked: String?)

/**
 * The Calls view's details pane on a tablet: the first call offered (the
 * newest follow-up) opens in it when none is open or the open one was
 * filtered away; the agent's own pick stays. Shrinking to a phone-sized
 * window drops only a call the app picked, so a ⅓ split shows the history
 * rather than a call nobody asked for.
 */
internal fun detailsPick(wide: Boolean, shownIds: List<String>, selected: String?, autoPicked: String?): DetailsPick {
    if (!wide) return DetailsPick(if (selected != null && selected == autoPicked) null else selected, null)
    val first = shownIds.firstOrNull() ?: return DetailsPick(selected, autoPicked)
    if (selected == null || selected !in shownIds) return DetailsPick(first, first)
    return DetailsPick(selected, if (selected == autoPicked) autoPicked else null)
}
