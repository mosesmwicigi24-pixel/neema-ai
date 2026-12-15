package ke.co.bethanyhouse.neema.feature.conversations

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.nestedscroll.NestedScrollConnection
import androidx.compose.ui.input.nestedscroll.NestedScrollSource
import androidx.compose.ui.input.nestedscroll.nestedScroll
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import ke.co.bethanyhouse.neema.core.ui.theme.Neema
import ke.co.bethanyhouse.neema.core.ui.theme.Palette
import ke.co.bethanyhouse.neema.core.ui.theme.SunriseTheme

private val Green = Palette.Moss600

/**
 * The Sunrise staff inbox list (SunriseInbox.tsx + ConversationsView.tsx):
 * visible queues (Chats · Repeat · Action · Pending · Paid), channel tabs,
 * who handles the chat, a compact search, then one row per person. On a
 * phone the bands scroll away while reading down and come back on the way
 * up, and the bottom navigation steps aside with them; a tablet keeps them
 * under the plant masthead.
 */
@OptIn(ExperimentalFoundationApi::class, ExperimentalMaterial3Api::class)
@Composable
internal fun ConversationList(
    vm: ConversationsViewModel,
    inbox: InboxUi,
    listUi: ListUi,
    rows: List<RowGroup>,
    activeId: String,
    perms: InboxPerms,
    modifier: Modifier = Modifier,
    /** Held by the screen, so the list keeps its place while a thread covers it. */
    state: androidx.compose.foundation.lazy.LazyListState = rememberLazyListState(),
    /** Ctrl+F / Ctrl+K (a hardware keyboard) puts the cursor in the search box. */
    searchFocus: FocusRequester? = null,
    /** Inbox AND order access: Repeat, Pending and Paid. */
    canSeePayments: Boolean = false,
) {
    val c = Neema.colors
    val s = SunriseTheme.colors()
    val summary = inbox.summary
    val f = inbox.filters
    val me = perms.me
    val desk = LocalPaymentDesk.current
    // Badges are counted by the SERVER over every conversation; a count over a
    // paged list would be a count of one page. Fallbacks only before it answers.
    val fallback = remember(inbox.cache, summary, me) { if (summary == null) localBadges(inbox.cache.values, me) else null }
    val allTags = summary?.tags ?: fallback?.tags.orEmpty()
    val heldIds = remember(rows, listUi.selected) { vm.selectedHeldIds() }
    val queues = Sunrise.visibleQueues(canSeePayments, desk != null)
    val openDesk = listUi.desk.takeIf { it.isNotEmpty() && desk != null && canSeePayments }
    val queue = openDesk ?: Sunrise.queueOf(f)
    // Lost access (or the desk went away) while a gated queue was open: back to Chats.
    LaunchedEffect(canSeePayments, desk != null, queue) {
        if (queues.none { it.key == queue }) vm.chooseQueue("all")
    }
    val focus = searchFocus ?: remember { FocusRequester() }
    var searchOpen by rememberSaveable { mutableStateOf(false) }
    val searchShown = searchOpen || listUi.search.isNotEmpty()
    LaunchedEffect(searchOpen) { if (searchOpen) runCatching { focus.requestFocus() } }

    // The web keeps the controls in the scrolling list. They pin on the way up
    // and leave with the rows on the way down, without resizing the list's viewport.
    val foldable = s.phone && openDesk == null && !listUi.selectMode && !listUi.showFilters && !searchShown
    var folded by remember(queue, f.channel, f.owner, foldable) { mutableStateOf(false) }
    val scrollThreshold = with(LocalDensity.current) { 8.dp.toPx() }
    val scrollBands = remember(state, queue, f.channel, f.owner, foldable, scrollThreshold) {
        if (foldable) InboxBandScroll(scrollThreshold, { state.canScrollBackward }) { folded = it }
        else null
    }
    LaunchedEffect(state, scrollBands) {
        snapshotFlow { state.canScrollBackward }.collect { if (!it) scrollBands?.reset() }
    }
    val reading = folded
    SideEffect { vm.dash.inboxReading.value = reading }
    DisposableEffect(vm.dash) { onDispose { vm.dash.inboxReading.value = false } }

    val counts = { key: String -> queueCount(key, summary, desk) }
    val channelUnread = { id: String -> (summary?.unreadChats ?: summary?.unreadMessages)?.get(id) ?: fallback?.channels?.get(id) ?: 0 }
    val bands = @Composable {
        Column(Modifier.fillMaxWidth().background(if (s.phone) s.surfaceControls else Color.Transparent)) {
            Box(Modifier.padding(start = if (s.phone) 16.dp else 0.dp, end = if (s.phone) 16.dp else 0.dp, top = if (s.phone) 6.dp else 0.dp, bottom = 4.dp)) {
                SunriseQueueTabs(queues, queue, counts, s) { vm.chooseQueue(it); searchOpen = false }
            }
            if (openDesk == null) Column(Modifier.padding(horizontal = if (s.phone) 16.dp else 2.dp).padding(bottom = if (s.phone) 5.dp else 0.dp)) {
                SunriseChannels(f.channel, if (openDesk != null) { _ -> 0 } else channelUnread, s, vm::setChannel)
                if (listUi.selectMode) SelectBar(listUi, rows, vm)
                else SunriseToolbar(
                    handler = Sunrise.handlerOf(f), searchOpen = searchShown, filtersOpen = listUi.showFilters, s = s,
                    onHandler = vm::setHandler,
                    onSearch = { if (searchShown) runCatching { focus.requestFocus() } else searchOpen = true },
                    onSelect = { vm.enterSelect() }, onFilters = vm::toggleFilters,
                )
                if (searchShown && !listUi.selectMode) SunriseSearchField(listUi.search, s, focus, vm::setSearch) { vm.setSearch(""); searchOpen = false }
                // ── Extra filters: tags, then human / paused ──
                if (listUi.showFilters) {
                    Spacer(Modifier.height(8.dp))
                    if (allTags.isNotEmpty()) {
                        FlowRowCompat {
                            FilterPill("All tags", f.tag == null) { vm.setTag(null) }
                            allTags.forEach { tag -> FilterPill(tag, f.tag == tag) { vm.setTag(if (f.tag == tag) null else tag) } }
                        }
                        Spacer(Modifier.height(6.dp))
                    }
                    FlowRowCompat {
                        listOf("all", "human", "paused").forEach { m ->
                            FilterPill(m.replaceFirstChar { it.uppercase() }, f.mode == m && f.owner == "all") { vm.setExtraMode(m) }
                        }
                    }
                    Spacer(Modifier.height(8.dp))
                }
            }
        }
    }
    val caption = if (openDesk == null && queue == "attention") {
        if (summary?.attention == null) "Waiting for inbox data…" else "Unread requests for help and due follow-ups"
    } else null
    val health = when {
        !inbox.loadError -> null
        inbox.errorText?.startsWith("No connection") == true -> "Offline" + if (rows.isNotEmpty()) " · Showing saved chats" else ""
        else -> "Couldn’t refresh chats" + if (rows.isNotEmpty()) " · Showing saved chats" else ""
    }

    Column(modifier.background(s.paper)) {
        if (!s.phone) {
            SunriseMast(if (openDesk != null) "Payment review" else "Inbox", summary?.human, s) { bands() }
            HorizontalDivider(color = s.line)
        } else if (openDesk != null) {
            bands()
            HorizontalDivider(color = s.line)
        }
        if (health != null && rows.isNotEmpty()) SunriseHealth(health, vm::refresh)
        if (openDesk != null && desk != null) {
            desk.content(openDesk == "paid", Modifier.fillMaxWidth().weight(1f))
            return@Column
        }
        if (!s.phone && caption != null) SunriseCaption(caption, s)

        // ── The list — paged: the next page loads as it nears its end ──
        val nearEnd by remember { derivedStateOf { (state.layoutInfo.visibleItemsInfo.lastOrNull()?.index ?: 0) >= state.layoutInfo.totalItemsCount - 6 } }
        LaunchedEffect(nearEnd, inbox.hasMore, inbox.loadingMore, rows.size) {
            if (nearEnd && inbox.hasMore && !inbox.loadingMore && !inbox.moreError) vm.loadMore()
        }
        PullToRefreshBox(isRefreshing = inbox.loading && rows.isNotEmpty(), onRefresh = vm::refresh, modifier = Modifier.weight(1f)) {
            val listModifier = if (scrollBands != null) Modifier.nestedScroll(scrollBands) else Modifier
            LazyColumn(state = state, modifier = listModifier.fillMaxSize()) {
                if (s.phone) {
                    val controls: @Composable () -> Unit = {
                        Column(Modifier.fillMaxWidth().background(s.paper)) {
                            bands()
                            if (caption != null) SunriseCaption(caption, s)
                            HorizontalDivider(color = s.line)
                        }
                    }
                    if (reading) item(key = "inbox-controls") { controls() }
                    else stickyHeader(key = "inbox-controls") { controls() }
                    item(key = "title", contentType = "title") { SunriseInboxTitle(f.channel, s) }
                }
                if (rows.isEmpty()) item(key = "empty") {
                    Box(Modifier.fillMaxWidth().padding(vertical = 64.dp), contentAlignment = Alignment.Center) {
                        when {
                            // A filter's first page is on its way — "none found" would be a
                            // claim the server has not made yet.
                            inbox.loading -> EmptyText("Loading…")
                            inbox.loadError -> Column(horizontalAlignment = Alignment.CenterHorizontally) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    EmptyText("Couldn't load — ")
                                    Text(
                                        "Retry", fontSize = ChatType.text, fontWeight = FontWeight.Medium, color = Green,
                                        modifier = Modifier.clip(RoundedCornerShape(6.dp)).clickable(onClickLabel = "Retry loading conversations", onClick = vm::refresh)
                                            .padding(horizontal = 4.dp, vertical = 2.dp),
                                    )
                                }
                                inbox.errorText?.let {
                                    Text(it, fontSize = ChatType.text, color = Palette.Sage400, textAlign = androidx.compose.ui.text.style.TextAlign.Center, modifier = Modifier.padding(top = 4.dp, start = 24.dp, end = 24.dp))
                                }
                            }
                            !inbox.freshLoaded -> EmptyText("Loading…")
                            f.q.isNotBlank() -> Column(horizontalAlignment = Alignment.CenterHorizontally) {
                                // An empty list under a search says why, and how to undo it.
                                EmptyText("No chats match “${f.q.trim()}”")
                                Spacer(Modifier.height(12.dp))
                                Text(
                                    "Clear search", fontSize = ChatType.text, fontWeight = FontWeight.Medium, color = Palette.Moss700,
                                    modifier = Modifier.clip(RoundedCornerShape(8.dp)).background(Color(0xFFEEF5E8))
                                        .clickable { vm.setSearch(""); searchOpen = false }.padding(horizontal = 12.dp, vertical = 6.dp),
                                )
                            }
                            else -> EmptyText("No conversations found")
                        }
                    }
                }
                itemsIndexed(rows, key = { _, g -> g.key }, contentType = { _, _ -> "row" }) { i, g ->
                    // Only what THIS row draws: typing in the search box or picking another
                    // row leaves every other row's parameters equal, so they skip.
                    val act = if (activeId.isNotEmpty() && g.siblings.any { it.id == activeId }) activeId else ""
                    val claimed = canSeePayments && desk != null && g.siblings.any { it.id in desk.claims }
                    SunriseRow(
                        g, act, me, listUi.selectMode, g.key in listUi.selected, claimed, s, first = i == 0,
                        onOpen = { id -> vm.select(id) }, onToggle = { vm.toggleRow(g.key) }, onHold = { vm.enterSelect(g.key) },
                    )
                }
                if (rows.isNotEmpty() && (inbox.loadingMore || inbox.hasMore)) item(key = "more") {
                    Box(Modifier.fillMaxWidth().padding(vertical = 16.dp), contentAlignment = Alignment.Center) {
                        if (inbox.loadingMore) Text("Loading more…", fontSize = ChatType.text, color = Palette.Sage300)
                        else if (inbox.moreError) TextButton(onClick = { vm.loadMore(force = true) }) {
                            Text("Couldn’t load more · Retry", fontSize = ChatType.text, color = Green)
                        }
                        else TextButton(onClick = { vm.loadMore() }) { Text("Load more conversations", fontSize = ChatType.text, color = Green) }
                    }
                }
            }
        }

        // ── Bulk action bar — only while selecting ──
        if (listUi.selectMode) {
            HorizontalDivider(color = if (c.isDark) c.border else Palette.Hairline2)
            Row(Modifier.fillMaxWidth().background(if (c.isDark) c.bg3 else Palette.SageStrip).padding(horizontal = 12.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(
                        if (listUi.selected.isEmpty()) "Tap chats to select" else "${listUi.selected.size} chat${if (listUi.selected.size == 1) "" else "s"} selected",
                        fontSize = ChatType.text, fontWeight = FontWeight.Medium, color = if (c.isDark) c.text else Palette.SageDeep,
                    )
                    if (listUi.selected.isNotEmpty()) Text(
                        if (heldIds.isEmpty()) "none are human-held" else "${heldIds.size} to hand back to Neema",
                        fontSize = ChatType.text, color = c.muted,
                    )
                }
                Button(
                    onClick = vm::releaseSelected, enabled = !listUi.bulkBusy && heldIds.isNotEmpty(),
                    colors = ButtonDefaults.buttonColors(containerColor = Green, contentColor = Color.White, disabledContainerColor = Green.copy(alpha = 0.4f), disabledContentColor = Color.White), shape = RoundedCornerShape(8.dp),
                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 4.dp), modifier = Modifier.webHeight(32.dp),
                ) { Text(if (listUi.bulkBusy) "Releasing…" else "Release" + if (heldIds.isNotEmpty()) " ${heldIds.size}" else "", fontSize = ChatType.text, fontWeight = FontWeight.SemiBold) }
            }
        }
    }
}

/** "N selected" with Select all / Clear and Cancel, in place of the toolbar while selecting. */
@Composable
private fun SelectBar(listUi: ListUi, rows: List<RowGroup>, vm: ConversationsViewModel) {
    val c = Neema.colors
    Row(Modifier.fillMaxWidth().heightIn(min = 38.dp).padding(bottom = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        Text("${listUi.selected.size} selected", fontSize = ChatType.text, fontWeight = FontWeight.SemiBold, color = c.text, modifier = Modifier.weight(1f))
        TextButton(onClick = vm::selectAllOrClear) {
            Text(if (listUi.selected.size == rows.size && rows.isNotEmpty()) "Clear" else "Select all", fontSize = ChatType.text, fontWeight = FontWeight.Medium, color = if (c.isDark) Green else Palette.Moss700)
        }
        TextButton(onClick = vm::exitSelect) { Text("Cancel", fontSize = ChatType.text, fontWeight = FontWeight.Medium, color = c.muted) }
    }
}

@Composable
private fun EmptyText(text: String) = Text(text, fontSize = ChatType.text, color = if (Neema.colors.isDark) Neema.colors.muted else Palette.Sage300)

/** The tab and chip counts from the loaded rows, for the moment before the server's summary answers. */
private class LocalBadges(val unread: Int, val human: Int, val yours: Int, val tags: List<String>, val channels: Map<String, Int>)

private fun localBadges(all: Collection<ke.co.bethanyhouse.neema.core.model.Conversation>, me: String?): LocalBadges {
    var unread = 0; var human = 0; var yours = 0
    val tags = java.util.TreeSet<String>()
    // The chips count unread CHATS ("5 chats not opened → 5"); "all" counts a
    // person's threads as one row, as the inbox shows them.
    val channels = HashMap<String, Int>()
    val rows = HashSet<String>()
    for (c in all) {
        if (c.unread > 0) {
            unread++
            rows += c.personId ?: c.id
            channels[c.channel] = (channels[c.channel] ?: 0) + 1
        }
        if (c.interceptMode == "human") { human++; if (c.assignedAgentId == me) yours++ }
        tags += c.tags
    }
    channels["all"] = rows.size
    return LocalBadges(unread, human, yours, tags.toList(), channels)
}

@Composable
private fun FilterPill(label: String, active: Boolean, onClick: () -> Unit) {
    val t = tint(Palette.Willow100, Palette.Willow600)
    Text(
        label, fontSize = ChatType.text, fontWeight = FontWeight.Medium, color = if (active) Color.White else t.fg,
        modifier = Modifier.clip(RoundedCornerShape(6.dp)).background(if (active) Green else t.bg).clickable(onClick = onClick)
            .padding(horizontal = 10.dp, vertical = 4.dp),
    )
}



/** Reacts to consumed movement so empty lists and an outward drag at an edge stay put. */
internal class InboxBandScroll(
    private val threshold: Float,
    private val canScrollBackward: () -> Boolean,
    private val setFolded: (Boolean) -> Unit,
) : NestedScrollConnection {
    private var distance = 0f

    override fun onPostScroll(consumed: Offset, available: Offset, source: NestedScrollSource): Offset {
        if (!canScrollBackward()) {
            reset()
        } else {
            distance -= consumed.y
            if (kotlin.math.abs(distance) >= threshold) {
                setFolded(distance > 0f)
                distance = 0f
            }
        }
        return Offset.Zero
    }

    fun reset() {
        distance = 0f
        setFolded(false)
    }
}
