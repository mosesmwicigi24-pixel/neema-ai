package ke.co.bethanyhouse.neema.conversations

import ke.co.bethanyhouse.neema.core.api.InboxQuery
import ke.co.bethanyhouse.neema.core.model.Conversation
import ke.co.bethanyhouse.neema.core.model.InboxSummary
import ke.co.bethanyhouse.neema.core.notify.AlertTray
import ke.co.bethanyhouse.neema.core.ui.components.Portraits
import ke.co.bethanyhouse.neema.feature.conversations.CustomerFacts
import ke.co.bethanyhouse.neema.feature.conversations.InboxUi
import ke.co.bethanyhouse.neema.feature.conversations.Sunrise
import ke.co.bethanyhouse.neema.feature.conversations.filterKeyOf
import ke.co.bethanyhouse.neema.feature.conversations.groupRows
import org.junit.Assert.*
import org.junit.Test

/** The Sunrise inbox's rules — apps/web/tests/customerFacts.test.mjs and alertTray.test.mjs, plus the queues. */
class SunriseInboxTest {

    private fun conv(
        id: String = "c", channel: String = "whatsapp", mode: String = "human", agent: String? = "a", agentName: String? = "Mary Jane",
        person: String? = null, stage: String? = null, waId: String? = null, unread: Int = 0, followUp: Boolean = false,
    ) = Conversation(
        id = id, channel = channel, interceptMode = mode, assignedAgentId = agent, assignedAgentName = agentName,
        personId = person, leadStage = stage, waId = waId, unread = unread, followUpDue = followUp,
    )

    // ── customerFacts.test.mjs ──

    @Test fun onlyTheSignedInHolderOfAHumanConversationGetsYou() {
        val c = conv()
        assertEquals("You", CustomerFacts.handlingLabel(c, "a").label)
        assertTrue(CustomerFacts.handlingLabel(c, "a").mine)
        assertTrue(CustomerFacts.handlingLabel(c, "a").assigned)
        assertEquals("Mary", CustomerFacts.handlingLabel(c, "b").label)
        assertFalse(CustomerFacts.handlingLabel(c, null).mine)
        assertEquals("Unassigned", CustomerFacts.handlingLabel(c.copy(assignedAgentId = null), null).label)
        assertEquals("Agent", CustomerFacts.handlingLabel(c.copy(assignedAgentName = "  "), "b").label)
        for ((mode, label) in listOf("ai" to "Neema", "paused" to "Paused")) {
            val r = CustomerFacts.handlingLabel(c.copy(interceptMode = mode), "a")
            assertEquals(label, r.label)
            assertFalse(r.mine)
        }
    }

    @Test fun missingNumbersAndPlatformIdentifiersNeverBecomePhoneNumbers() {
        val wa = "254700000000"
        assertEquals(wa, CustomerFacts.chatNumber("whatsapp", wa))
        for (ch in listOf("facebook", "messenger", "instagram", "tiktok")) assertEquals("", CustomerFacts.chatNumber(ch, wa))
        for (v in listOf(null, "123", "1234567890123456", "abc12345678")) assertEquals("", CustomerFacts.chatNumber("whatsapp", v))
    }

    @Test fun leadStageIsSharedOnlyAcrossUnambiguousLinkedProfilesNeverByName() {
        val row = conv(channel = "messenger", person = "one")
        val linked = row.copy(id = "l", channel = "whatsapp", leadStage = "qualified")
        val other = linked.copy(id = "o", personId = "two", leadStage = "lost")
        assertEquals("qualified", CustomerFacts.withLeadStage(row, listOf(linked, other)).leadStage)
        assertNull(CustomerFacts.withLeadStage(row, listOf(other)).leadStage)
        assertNull(CustomerFacts.withLeadStage(row.copy(personId = null), listOf(other.copy(personId = null))).leadStage)
        val conflict = linked.copy(id = "w", leadStage = "won")
        assertEquals("Check stage", CustomerFacts.withLeadStage(row, listOf(linked, conflict)).leadStage)
        assertEquals("qualified", CustomerFacts.withLeadStage(linked, listOf(conflict)).leadStage)
        assertNull(row.leadStage)
    }

    @Test fun stageDefaultsToNewAndFlagsOnlyForIsoCodes() {
        assertEquals("new", CustomerFacts.stageOf(conv(stage = " ")))
        assertEquals("Closed won", CustomerFacts.stageLabel("closed_won"))
        assertEquals("🇰🇪", CustomerFacts.flagOf("ke"))
        assertNull(CustomerFacts.flagOf("Kenya"))
        assertNull(CustomerFacts.flagOf(null))
    }

    @Test fun rowsShareALinkedChannelsStage() {
        val a = conv(id = "a", person = "p", channel = "messenger", mode = "ai").copy(lastMessageAt = "2026-12-01T10:00:00Z")
        val b = conv(id = "b", person = "p", channel = "whatsapp", mode = "ai", stage = "proposal").copy(lastMessageAt = "2026-11-01T10:00:00Z")
        val s = InboxUi(cache = mapOf("a" to a, "b" to b), orderKey = filterKeyOf(InboxQuery()), orderIds = listOf("a", "b"))
        val rows = groupRows(s, "me")
        assertEquals(1, rows.size)
        assertEquals("a", rows[0].rep.id)
        assertEquals("proposal", rows[0].sharedStage)
    }

    // ── alertTray.test.mjs ──

    @Test fun alertsKeepAReliableTime() {
        assertEquals(1_700_000_000_000L, AlertTray.alertTime("1700000000", 1_710_000_000_000L))
        assertEquals(1_700_000_000_123L, AlertTray.alertTime("1700000000123", 1_710_000_000_000L))
        assertEquals(1000L, AlertTray.alertTime("bad", 1000L))
        assertEquals(1000L, AlertTray.alertTime(null, 1000L))
        // Never in the future.
        assertEquals(1000L, AlertTray.alertTime("2026-12-13T10:00:00Z", 1000L))
        assertEquals("first", AlertTray.conversationOf(null, "first", "x"))
        assertEquals("x", AlertTray.conversationOf("", null, "x"))
    }

    @Test fun theTrayKeepsTheNewestSixty() {
        var items = emptyList<Int>()
        for (i in 0 until 65) items = AlertTray.add(items, i)
        assertEquals(60, items.size)
        assertEquals(64, items.first())
        assertEquals(5, items.last())
    }

    @Test fun muteExpiresAndNeverAppliesToIncomingCalls() {
        assertTrue(AlertTray.silent("transfer", -1, 0))
        assertTrue(AlertTray.silent("order", 101, 100))
        assertFalse(AlertTray.silent("order", 101, 101))
        assertFalse(AlertTray.silent("incoming_call", -1, 0))
        assertFalse(AlertTray.silent("order", 0, 100))
    }

    // ── Avatar.tsx portraits ──

    @Test fun portraitsMatchTheWebHash() {
        // Values from the web's own hash (node): abc 0, a UUID 5, an emoji 1, Grace 2.
        assertEquals(0, Portraits.index("abc"))
        assertEquals(5, Portraits.index("5f0c1e2a-0000-4d1b-9c3e-123456789abc"))
        assertEquals(1, Portraits.index("😀x"))
        assertEquals(2, Portraits.index("Grace"))
    }

    // ── Queues and handlers (SunriseInbox.tsx / ConversationsView.tsx) ──

    @Test fun queuesMapToServerFiltersAndStartClean() {
        val busy = InboxQuery(channel = "instagram", tag = "vip", q = "rose", owner = "yours")
        val repeat = Sunrise.chooseQueue(busy, "returning")
        assertEquals(InboxQuery(tab = "returning"), repeat)
        assertEquals("returning", Sunrise.queueOf(repeat))
        val action = Sunrise.chooseQueue(repeat, "attention")
        assertEquals(InboxQuery(queue = "attention"), action)
        assertEquals("attention", Sunrise.queueOf(action))
        // The same queue keeps its filters; Chats always starts clean.
        val narrowed = action.copy(channel = "whatsapp")
        assertEquals(narrowed, Sunrise.chooseQueue(narrowed, "attention"))
        assertEquals(InboxQuery(), Sunrise.chooseQueue(narrowed.copy(queue = "all"), "all"))
    }

    @Test fun handlersToggleAndNeemaIsAMode() {
        val ai = Sunrise.chooseHandler(InboxQuery(), "ai")
        assertEquals("ai", ai.mode)
        assertEquals("all", ai.owner)
        assertEquals("ai", Sunrise.handlerOf(ai))
        val me = Sunrise.chooseHandler(ai, "yours")
        assertEquals("all", me.mode)
        assertEquals("yours", me.owner)
        assertEquals(InboxQuery(), Sunrise.chooseHandler(me, "yours"))
    }

    @Test fun gatedQueuesNeedOrderAccessAndADesk() {
        assertEquals(listOf("all", "attention"), Sunrise.visibleQueues(false, true).map { it.key })
        assertEquals(listOf("all", "returning", "attention"), Sunrise.visibleQueues(true, false).map { it.key })
        assertEquals(listOf("all", "returning", "attention", "pending", "paid"), Sunrise.visibleQueues(true, true).map { it.key })
    }

    @Test fun countsReadAsTheWebShowsThem() {
        assertEquals("–", Sunrise.countLabel(null))
        assertEquals("0", Sunrise.countLabel(0))
        assertEquals("999+", Sunrise.countLabel(1000))
        assertEquals("12+", Sunrise.countLabel(12, more = true))
        val s = InboxSummary(total = 40, returning = null, attention = 3)
        assertEquals(40, Sunrise.countOf("all", s))
        assertNull(Sunrise.countOf("returning", s))
        assertEquals(3, Sunrise.countOf("attention", s))
    }

    @Test fun ownerFiltersMatchTheWeb() {
        val mine = conv(agent = "me")
        val theirs = conv(agent = "x")
        val waiting = conv(agent = null)
        val bot = conv(mode = "ai", agent = null)
        fun pick(owner: String) = listOf(mine, theirs, waiting, bot).filter { Sunrise.matches(it, InboxQuery(owner = owner), "me", null) }
        assertEquals(listOf(mine), pick("yours"))
        assertEquals(listOf(theirs), pick("team"))
        assertEquals(listOf(waiting), pick("waiting"))
        assertEquals(listOf(mine, theirs, waiting), pick("human"))
        assertEquals(listOf(bot), listOf(mine, bot).filter { Sunrise.matches(it, Sunrise.chooseHandler(InboxQuery(), "ai"), "me", null) })
    }

    @Test fun actionNeedsAnUnreadRequestForHelpOrADueFollowUp() {
        val f = InboxQuery(queue = "attention")
        val summary = InboxSummary(attention = 2)
        assertTrue(Sunrise.matches(conv(agent = null, unread = 2), f, "me", summary))
        assertTrue(Sunrise.matches(conv(agent = "me", unread = 1), f, "me", summary))
        assertFalse(Sunrise.matches(conv(agent = "x", unread = 1), f, "me", summary))
        assertFalse(Sunrise.matches(conv(mode = "ai", unread = 1), f, "me", summary))
        assertTrue(Sunrise.matches(conv(mode = "ai", followUp = true), f, "me", summary))
        // An older server that doesn't count the queue: nothing, rather than everything.
        assertFalse(Sunrise.matches(conv(agent = null, unread = 2), f, "me", InboxSummary()))
    }

    @Test fun filterKeysTellQueuesAndOwnersApart() {
        assertNotEquals(filterKeyOf(InboxQuery()), filterKeyOf(InboxQuery(queue = "attention")))
        assertNotEquals(filterKeyOf(InboxQuery()), filterKeyOf(InboxQuery(owner = "team")))
    }
}
