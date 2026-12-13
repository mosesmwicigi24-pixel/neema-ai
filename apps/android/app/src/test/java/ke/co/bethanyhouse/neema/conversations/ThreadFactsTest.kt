package ke.co.bethanyhouse.neema.conversations

import ke.co.bethanyhouse.neema.core.model.Conversation
import ke.co.bethanyhouse.neema.core.net.NeemaJson
import ke.co.bethanyhouse.neema.feature.conversations.CustomerGlance
import ke.co.bethanyhouse.neema.feature.conversations.PrivateReply
import ke.co.bethanyhouse.neema.feature.conversations.ThreadFacts
import ke.co.bethanyhouse.neema.feature.conversations.ThreadMsg
import org.junit.Assert.*
import org.junit.Test

/** The chat header's facts (apps/web/tests/customerFacts.test.mjs) and the thread's private-reply receipts. */
class ThreadFactsTest {
    private fun conv(mode: String, agentId: String? = null, agentName: String? = null) =
        Conversation(id = "c", interceptMode = mode, assignedAgentId = agentId, assignedAgentName = agentName)

    @Test fun onlyTheSignedInHolderOfAHumanConversationGetsYou() {
        val c = conv("human", "a", "Mary Jane")
        val me = ThreadFacts.handling(c, "a")
        assertEquals("You", me.label); assertTrue(me.mine); assertTrue(me.assigned)
        assertEquals("Mary", ThreadFacts.handling(c, "b").label)
        assertFalse(ThreadFacts.handling(c, null).mine)
        assertEquals("Unassigned", ThreadFacts.handling(c.copy(assignedAgentId = null), null).label)
        for ((mode, label) in listOf("ai" to "Neema", "paused" to "Paused")) {
            val r = ThreadFacts.handling(c.copy(interceptMode = mode), "a")
            assertEquals(label, r.label); assertFalse(r.mine)
        }
    }

    @Test fun missingNumbersAndPlatformIdentifiersNeverBecomePhoneNumbers() {
        val wa = "254700000000"
        assertEquals(wa, ThreadFacts.chatNumber("whatsapp", wa))
        for (ch in listOf("facebook", "messenger", "instagram", "tiktok")) assertEquals("", ThreadFacts.chatNumber(ch, wa))
        for (v in listOf(null, "123", "1234567890123456", "abc12345678")) assertEquals("", ThreadFacts.chatNumber("whatsapp", v))
    }

    @Test fun leadStageIsSharedOnlyAcrossUnambiguousLinkedProfiles() {
        val row = Conversation(id = "1", name = "Grace", personId = "one", channel = "messenger")
        val linked = row.copy(id = "2", channel = "whatsapp", leadStage = "qualified")
        val other = linked.copy(id = "3", personId = "two", leadStage = "lost")
        assertEquals("qualified", ThreadFacts.withLeadStage(row, listOf(linked, other)).leadStage)
        assertEquals("Check stage", ThreadFacts.withLeadStage(row, listOf(linked, linked.copy(id = "4", leadStage = "won"))).leadStage)
        assertNull(ThreadFacts.withLeadStage(row.copy(personId = null), listOf(linked)).leadStage)
        assertEquals("new", ThreadFacts.stage(row))
        assertEquals("Check Stage", ThreadFacts.stageLabel("Check stage"))
    }

    @Test fun countryFlagAndName() {
        assertEquals("🇰🇪", ThreadFacts.flag("ke"))
        assertNull(ThreadFacts.flag("KEN"))
        assertEquals("Kenya", ThreadFacts.country("KE", null))
        assertEquals("Somewhere", ThreadFacts.country(null, " Somewhere "))
        assertTrue(ThreadFacts.phoneIsName("+254 700 000000", "+254 700 000000"))
        assertFalse(ThreadFacts.phoneIsName("Grace", "+254 700 000000"))
    }

    @Test fun theGlanceShowsOnlyRealMoney() {
        val g = CustomerGlance.of(NeemaJson.parseToJsonElement(
            """{"lead_score":72,"collected":[{"currency":"KES","amount":12000,"orders":2},{"currency":"kes","amount":5,"orders":1},{"currency":"USD","amount":0,"orders":1},{"currency":"USD","amount":"9","orders":1}]}"""))!!
        assertEquals(72, g.leadScore)
        assertEquals(listOf("KES"), ThreadFacts.money(g).map { it.currency })
        assertEquals("12,000", ThreadFacts.amount(12000.0))
        assertEquals("1,250.5", ThreadFacts.amount(1250.5))
        assertNull(CustomerGlance.of(NeemaJson.parseToJsonElement("null")))
    }

    @Test fun aPrivateReplyShowsOnceUnderThePublicReplyWhenLoaded() {
        fun msg(json: String) = NeemaJson.decodeFromString(ThreadMsg.serializer(), json)
        val pr = """"private_reply":{"comment_id":"cm1","text":"Hi","status":"accepted","translation":null,
            "messenger_conversation_id":"conv-2","thread_url":"https://business.facebook.com/x","page_inbox_url":"javascript:x"}"""
        val comment = msg("""{"id":"a","direction":"inbound",$pr}""")
        val reply = msg("""{"id":"b","direction":"outbound",$pr}""")
        val r = comment.privateReply!!
        assertEquals("Accepted by Messenger", r.statusLabel)
        assertNull(r.pageInboxUrl) // only web links leave the app
        assertEquals(mapOf("cm1" to "a"), ThreadFacts.privateReplyAnchors(listOf(comment to comment.privateReply)))
        assertEquals(mapOf("cm1" to "b"), ThreadFacts.privateReplyAnchors(listOf(comment to comment.privateReply, reply to reply.privateReply)))
        assertEquals("Send unconfirmed", PrivateReply.of(NeemaJson.parseToJsonElement("""{"comment_id":"x","status":"odd"}"""))!!.statusLabel)
    }
}
