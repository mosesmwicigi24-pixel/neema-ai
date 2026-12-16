package ke.co.bethanyhouse.neema.feature.conversations

import ke.co.bethanyhouse.neema.core.model.Conversation
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.MoreHoriz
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
    compactInbox: Boolean = false,
    phoneSearchOpen: Boolean = false,
    onClosePhoneSearch: (() -> Unit)? = null,
    onQueueActivity: ((String) -> Unit)? = null,
    onQueueAssignment: ((String) -> Unit)? = null,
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
    val queues = Sunrise.visibleQueues(canSeePayments, desk != null, includeMine = compactInbox)
    val openDesk = listUi.desk.takeIf { !phoneSearchOpen && it.isNotEmpty() && desk != null && canSeePayments }
    val queue = openDesk ?: if (compactInbox && f.owner == "yours") "yours" else Sunrise.queueOf(f)
    // Lost access (or the desk went away) while a gated queue was open: back to Chats.
    LaunchedEffect(canSeePayments, desk != null, queue) {
        if (queues.none { it.key == queue }) vm.chooseQueue("all")
    }
    val focus = searchFocus ?: remember { FocusRequester() }
    var searchOpen by rememberSaveable { mutableStateOf(false) }
    val searchShown = if (compactInbox) phoneSearchOpen else searchOpen || listUi.search.isNotEmpty()
    var moreOpen by rememberSaveable { mutableStateOf(false) }
    var reviewId by rememberSaveable { mutableStateOf<String?>(null) }
    var reviewKind by rememberSaveable { mutableStateOf("") }
    val review = reviewId?.let { inbox.cache[it] }
    if (review != null && (reviewKind != "purchases" || canSeePayments)) {
        val close = { reviewId = null }
        when (reviewKind) {
            "purchases" -> PurchaseHistoryReview(review, vm, close)
            "handoff" -> {
                val can = threadControls(review, perms)
                InboxQueueSheet("Review handoff", inboxName(review), close) {
                    Text(review.lastMessagePreview ?: "No messages yet")
                    val take = can.intercept || can.pickUp || can.takeOver
                    if (take || can.askHandover) {
                        Text(if (take) "You’ll handle this conversation. Automated replies will pause."
                            else "Ask the assigned teammate to hand over this conversation.")
                        TextButton(onClick = {
                            close()
                            when {
                                can.takeOver -> vm.takeOver(review.id, review.assignedAgentName)
                                take -> vm.intercept(review.id)
                                else -> vm.askHandover(review.id)
                            }
                        }) { Text(if (!take) "Ask for handoff" else if (can.takeOver) "Take over" else "Pick up") }
                    } else Text("The conversation has changed. Open the latest chat to continue.")
                    TextButton(onClick = close) { Text("Cancel") }
                }
            }
            "delivery" -> DeliveryRequestReview(review, close) { draft ->
                close()
                vm.select(review.id)
                vm.useAsReply(draft)
            }
        }
    }
    val selectedUnread = if (compactInbox && listUi.selectMode) vm.selectedUnreadIds() else emptyList()
    LaunchedEffect(phoneSearchOpen) { if (phoneSearchOpen) runCatching { focus.requestFocus() } }
    LaunchedEffect(searchOpen) { if (searchOpen) runCatching { focus.requestFocus() } }

    // The web keeps the controls in the scrolling list. They pin on the way up
    // and leave with the rows on the way down, without resizing the list's viewport.
    val foldable = s.phone && !compactInbox && openDesk == null && !listUi.selectMode && !listUi.showFilters && !searchShown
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
                SunriseQueueTabs(queues, queue, counts, s, compactInbox) { vm.chooseQueue(it, preservingChannel = compactInbox); searchOpen = false }
            }
            if (openDesk == null) Column(Modifier.padding(horizontal = if (s.phone) 16.dp else 2.dp).padding(bottom = if (s.phone) 5.dp else 0.dp)) {
                if (!compactInbox) SunriseChannels(f.channel, channelUnread, s, onChoose = vm::setChannel)
                if (listUi.selectMode) SelectBar(listUi, rows, vm)
                else if (!compactInbox) SunriseToolbar(
                    handler = Sunrise.handlerOf(f), searchOpen = searchShown, filtersOpen = listUi.showFilters, s = s,
                    onHandler = vm::setHandler,
                    onSearch = { if (searchShown) runCatching { focus.requestFocus() } else searchOpen = true },
                    onSelect = { vm.enterSelect() }, onFilters = vm::toggleFilters,
                )
                if (!compactInbox && searchShown && !listUi.selectMode) SunriseSearchField(listUi.search, s, focus, vm::setSearch) { vm.setSearch(""); searchOpen = false }
                // ── Extra filters: tags, then human / paused ──
                if (listUi.showFilters) {
                    Spacer(Modifier.height(8.dp))
                    if (compactInbox) FlowRowCompat {
                        Sunrise.HANDLERS.forEach { (id, label) ->
                            FilterPill(label, Sunrise.handlerOf(f) == id) { vm.setHandler(id) }
                        }
                    }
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
        if (compactInbox && phoneSearchOpen) {
            PhoneConversationSearch(f.channel, listUi.search, s, focus, vm::setSearch, onAll = vm::searchAllPhoneChannels) {
                vm.closePhoneSearch()
                onClosePhoneSearch?.invoke()
            }
        } else if (!s.phone) {
            SunriseMast(if (openDesk != null) "Payment review" else "Inbox", summary?.human, s) { bands() }
            HorizontalDivider(color = s.line)
        } else if (openDesk != null || compactInbox) {
            bands()
            HorizontalDivider(color = s.line)
        }
        if (health != null && rows.isNotEmpty()) SunriseHealth(health, vm::refresh)
        if (openDesk != null && desk != null) {
            desk.content(openDesk == "paid", Modifier.fillMaxWidth().weight(1f))
            if (!compactInbox) return@Column
        } else {
            if (caption != null && (!s.phone || compactInbox) && !phoneSearchOpen) SunriseCaption(caption, s)

            // ── The list — paged: the next page loads as it nears its end ──
            val nearEnd by remember { derivedStateOf { (state.layoutInfo.visibleItemsInfo.lastOrNull()?.index ?: 0) >= state.layoutInfo.totalItemsCount - 6 } }
            LaunchedEffect(nearEnd, inbox.hasMore, inbox.loadingMore, rows.size) {
                if ((!phoneSearchOpen || listUi.search.isNotBlank()) && nearEnd && inbox.hasMore && !inbox.loadingMore && !inbox.moreError) vm.loadMore()
            }
            PullToRefreshBox(isRefreshing = inbox.loading && rows.isNotEmpty(), onRefresh = vm::refresh, modifier = Modifier.weight(1f)) {
                val listModifier = if (scrollBands != null) Modifier.nestedScroll(scrollBands) else Modifier
                LazyColumn(state = state, modifier = listModifier.fillMaxSize()) {
                    if (s.phone && !compactInbox) {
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
                if (compactInbox && !phoneSearchOpen) item(key = "title", contentType = "title") { SunriseInboxTitle(f.channel, s, prominent = true) }
                if ((!phoneSearchOpen || listUi.search.isNotBlank()) && rows.isEmpty()) item(key = "empty") {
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
                itemsIndexed(if (phoneSearchOpen && listUi.search.isBlank()) emptyList() else rows, key = { _, g -> g.key }, contentType = { _, _ -> "row" }) { i, g ->
                    // Only what THIS row draws: typing in the search box or picking another
                    // row leaves every other row's parameters equal, so they skip.
                    val act = if (activeId.isNotEmpty() && g.siblings.any { it.id == activeId }) activeId else ""
                    val claimed = canSeePayments && desk != null && g.siblings.any { it.id in desk.claims }
                    SunriseRow(
                        g, act, me, listUi.selectMode, g.key in listUi.selected, claimed, s, first = i == 0,
                        onOpen = { id -> vm.select(id) }, onToggle = { vm.toggleRow(g.key) }, onHold = { vm.enterSelect(g.key) },
                    )
                    if (!listUi.selectMode && !searchShown && (queue == "returning" || queue == "attention")) {
                        val conv = g.siblings.firstOrNull { it.id == act } ?: g.rep
                        val count = g.siblings.maxOf { it.ordersCount }
                        val can = threadControls(conv, perms)
                        fun openReview(kind: String) { reviewKind = kind; reviewId = conv.id }
                        FlowRowCompat(modifier = Modifier.padding(start = 64.dp, end = 12.dp)) {
                            if (queue == "returning" && canSeePayments && count > 0) {
                                TextButton(onClick = { openReview("purchases") }) {
                                    Text("$count completed " + if (count == 1) "purchase" else "purchases")
                                }
                            }
                            if (queue == "attention") {
                                if (can.intercept || can.pickUp || can.takeOver || can.askHandover) {
                                    TextButton(onClick = { openReview("handoff") }) { Text("Review handoff") }
                                }
                                if (can.transfer && onQueueAssignment != null) {
                                    TextButton(onClick = { onQueueAssignment(conv.id) }) { Text("Assign to teammate") }
                                }
                                if (onQueueActivity != null) {
                                    TextButton(onClick = { onQueueActivity(conv.id) }) { Text("Activity history") }
                                }
                                if (perms.canHandle) {
                                    TextButton(onClick = { openReview("delivery") }) { Text("Review delivery request") }
                                }
                            }
                        }
                    }
                }
                if ((!phoneSearchOpen || listUi.search.isNotBlank()) && rows.isNotEmpty() && (inbox.loadingMore || inbox.hasMore)) item(key = "more") {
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

        }
        if (compactInbox && !phoneSearchOpen && !listUi.selectMode) {
            HorizontalDivider(color = s.line)
            Box(Modifier.fillMaxWidth().padding(horizontal = 16.dp).padding(top = 7.dp, bottom = 4.dp)) {
                SunriseChannels(f.channel, if (openDesk == null) channelUnread else { _ -> 0 }, s, onChoose = vm::setChannel, more = {
                    Box {
                        IconButton(onClick = { moreOpen = true }, modifier = Modifier.size(44.dp)) {
                            Icon(Icons.Filled.MoreHoriz, "More inbox options", tint = s.ink)
                        }
                        DropdownMenu(expanded = moreOpen, onDismissRequest = { moreOpen = false }) {
                            if (openDesk == null) DropdownMenuItem(text = { Text("Select") },
                                onClick = { moreOpen = false; vm.enterSelect() })
                            DropdownMenuItem(text = { Text("Filter") }, onClick = {
                                moreOpen = false
                                if (openDesk != null) vm.chooseQueue("all", preservingChannel = true)
                                vm.toggleFilters()
                            })
                    }
                }
            })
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
                if (compactInbox) TextButton(onClick = vm::markSelectedRead, enabled = !listUi.bulkBusy && selectedUnread.isNotEmpty()) {
                    Text("Mark as read", fontSize = ChatType.text)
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

@Composable
private fun PhoneConversationSearch(channel: String, query: String, s: ke.co.bethanyhouse.neema.core.ui.theme.SunriseColors,
                                    focus: FocusRequester, change: (String) -> Unit, onAll: () -> Unit, close: () -> Unit) {
    Column(Modifier.fillMaxWidth().background(s.paper)) {
        Row(Modifier.fillMaxWidth().background(s.surfaceControls).padding(horizontal = 20.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Text("Search conversations", fontSize = 20.sp, fontWeight = FontWeight.ExtraBold,
                color = s.ink, modifier = Modifier.weight(1f))
            TextButton(onClick = close) { Text("Close", color = s.ink) }
        }
        Column(Modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                val label = channel.replaceFirstChar { it.uppercase() }
                Text("Searching in ", fontSize = 13.sp, color = s.mutedInk)
                Text(if (channel == "all") "All channels" else label, fontSize = 12.sp, color = s.teal,
                    modifier = Modifier.background(s.subtle, RoundedCornerShape(20.dp)).padding(horizontal = 8.dp, vertical = 4.dp))
                if (channel != "all") TextButton(onClick = onAll) { Text("Search all channels", fontSize = 11.sp) }
            }
            Spacer(Modifier.height(8.dp))
            SunriseSearchField(query, s, focus, change) { change("") }
        }
        HorizontalDivider(color = s.line)
        if (query.isBlank()) {
            Column(Modifier.fillMaxWidth().padding(top = 28.dp, bottom = 12.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                Text("Find a conversation", fontSize = 16.sp, fontWeight = FontWeight.Bold, color = s.ink)
                Text("Search by name in this channel.", fontSize = 13.sp, color = s.mutedInk)
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun InboxQueueSheet(title: String, subtitle: String, close: () -> Unit, content: @Composable ColumnScope.() -> Unit) {
    val s = SunriseTheme.colors()
    ModalBottomSheet(onDismissRequest = close, containerColor = s.paper, contentColor = s.ink) {
        Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(20.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Text(title, fontSize = 23.sp, fontWeight = FontWeight.ExtraBold)
            Text(subtitle, color = s.mutedInk)
            content()
        }
    }
}

@Composable
private fun PurchaseHistoryReview(conv: Conversation, vm: ConversationsViewModel, close: () -> Unit) {
    var history by remember(conv.id) { mutableStateOf<CustomerGlance?>(null) }
    var loading by remember(conv.id) { mutableStateOf(true) }
    var failed by remember(conv.id) { mutableStateOf(false) }
    var attempt by remember(conv.id) { mutableIntStateOf(0) }
    val s = SunriseTheme.colors()
    LaunchedEffect(conv.id, attempt) {
        loading = true
        failed = false
        try {
            history = vm.glance(conv.id, purchases = true)
        } catch (cancelled: kotlinx.coroutines.CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            failed = true
        }
        loading = false
    }
    InboxQueueSheet("Purchase history", inboxName(conv), close) {
        when {
            loading -> Text("Loading purchases…")
            failed -> {
                Text("Couldn’t load purchase history.")
                TextButton(onClick = { attempt++ }) { Text("Retry") }
            }
            history?.purchases == null -> Text("Verified purchase history is unavailable.")
            history?.purchases?.isEmpty() == true -> Text("No completed purchases in Hub.")
            else -> {
                history?.collected.orEmpty().forEach { group ->
                    Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(s.accentSurface).padding(12.dp)) {
                        Text("Total paid · ${group.currency}")
                        Text(ke.co.bethanyhouse.neema.core.util.Fmt.currency(group.amount, group.currency),
                            fontSize = 22.sp, fontWeight = FontWeight.Bold)
                        Text("${group.orders} paid " + if (group.orders == 1) "order" else "orders")
                    }
                }
                history?.purchases.orEmpty().forEach { order ->
                    Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp)).background(s.subtle).padding(12.dp),
                        horizontalArrangement = Arrangement.SpaceBetween) {
                        Column {
                            Text(order.number ?: "Order", fontWeight = FontWeight.Bold)
                            Text(ke.co.bethanyhouse.neema.feature.conversations.customer.deskStamp(order.at), color = s.mutedInk)
                        }
                        Text(ke.co.bethanyhouse.neema.core.util.Fmt.currency(order.amount, order.currency), fontWeight = FontWeight.Bold)
                    }
                }
            }
        }
        TextButton(onClick = close) { Text("Done") }
    }
}

@Composable
private fun DeliveryRequestReview(conv: Conversation, close: () -> Unit, openDraft: (String) -> Unit) {
    val split = "Please confirm which items should go to each address, and send the delivery address and recipient contact for each shipment. We’ll check the schedule and any additional cost before confirming."
    val single = "Please confirm the one address and recipient contact for the whole order. We’ll check delivery and get back to you."
    var draft by rememberSaveable(conv.id) { mutableStateOf<String?>(null) }
    InboxQueueSheet("Review delivery request", inboxName(conv), close) {
        conv.lastMessagePreview?.let { Text(it) }
        Text("Choose the reply to draft. Delivery details are confirmed in Hub.")
        TextButton(onClick = { draft = split }) { Text("Ask for split-delivery details") }
        TextButton(onClick = { draft = single }) { Text("Confirm one delivery address") }
        draft?.let { Text(it) }
        TextButton(enabled = draft != null, onClick = { draft?.let(openDraft) }) { Text("Open reply draft") }
        TextButton(onClick = close) { Text("Return to Action") }
    }
}
