package ke.co.bethanyhouse.neema.customer

import ke.co.bethanyhouse.neema.core.model.ActivityEvent
import ke.co.bethanyhouse.neema.core.model.ActivityResponse
import ke.co.bethanyhouse.neema.core.model.PaymentEvidence
import ke.co.bethanyhouse.neema.core.model.PaymentReport
import ke.co.bethanyhouse.neema.core.net.NeemaJson
import ke.co.bethanyhouse.neema.feature.conversations.customer.*
import org.junit.Assert.*
import org.junit.Test

/** Mirrors apps/web/tests/customerJourney.test.mjs case for case. */
class CustomerJourneyTest {
    private val at = "2026-12-08T10:00:00+03:00"
    private val claim = PaymentEvidence(person = "customer", conversationId = "chat", reference = "BH-21", at = at)
    private val paid = PaymentEvidence(person = "customer", conversationId = "chat", order = "BH-21", at = "2026-12-08T07:01:00Z")
    private fun ev(id: String, kind: String = "", at: String? = this.at, label: String = "") = ActivityEvent(id = id, kind = kind, label = label, at = at)
    private fun Activity(e: JourneyEntry) = (e as JourneyEntry.Activity).event

    @Test fun theThreadRequiresBothTheSamePersonAndTheSameChat() {
        val rows = splitEvidence(listOf(claim, paid.copy(person = "other"), claim.copy(conversationId = "sibling")))
        assertEquals(listOf(claim), threadEvidence(rows, "chat", "customer"))
        assertEquals(emptyList<PaymentEvidence>(), threadEvidence(rows, "other", "customer"))
        assertEquals(emptyList<PaymentEvidence>(), threadEvidence(rows, "chat", null))
    }

    @Test fun aConversationWithNoLinkedPersonUsesOnlyItsOwnFallbackKey() {
        val local = claim.copy(person = "chat")
        val rows = splitEvidence(listOf(claim, local, local.copy(conversationId = "other")))
        assertEquals(listOf(local), threadEvidence(rows, "chat"))
    }

    @Test fun aLaterReportLeadsEvenIfAnotherOrderHasBeenApproved() {
        val later = claim.copy(at = "2026-12-08T07:10:00Z")
        val unrelated = paid.copy(order = "BH-22", at = "2026-12-08T07:20:00Z")
        val rows = splitEvidence(listOf(claim, paid, later, unrelated))
        assertEquals(listOf(later, unrelated, paid), threadEvidence(rows, "chat", "customer"))
        assertEquals(listOf(paid, unrelated), rows.paid)
    }

    @Test fun aMatchingApprovalClearsThatClaimAndLeavesUnmatchedReportsInView() {
        val other = claim.copy(reference = null)
        assertEquals(listOf(paid), threadEvidence(splitEvidence(listOf(claim, paid)), "chat", "customer"))
        assertEquals(listOf(other, paid), threadEvidence(splitEvidence(listOf(claim, other, paid)), "chat", "customer"))
    }

    @Test fun timelineSortsAbsoluteTimesKeepsSourceIdentitiesAndHandlesUnknownDates() {
        val rows = journeyEntries(listOf(
            ev("1", at = "2026-12-08T06:55:00Z").copy(sourceConversationId = "sibling"),
            ev("missing", at = null), ev("bad", at = "invalid"),
        ), listOf(paid))
        assertEquals(listOf("a:missing", "a:bad", "a:1", "p:0"), rows.map { it.key })
        assertEquals("sibling", Activity(rows[2]).sourceConversationId)
    }

    @Test fun activityKeepsDecisionsAndSkipsChatFlagsAndTechnicalSteps() {
        val rows = journeyEntries(listOf(
            ev("decision", "tool").copy(level = "customer", actor = "neema"),
            ev("flag1", "flag"), ev("steps", "tool").copy(level = "technical", count = 3),
        ), emptyList())
        assertEquals(listOf("a:decision"), rows.map { it.key })
        assertEquals("neema", Activity(rows[0]).actor)
    }

    @Test fun restrictedActivityKeepsOnlySafeEventsEvenWithAStalePrivilegedResponse() {
        val events = listOf("order", "tool", "future_kind", "stage").map { kind ->
            ActivityEvent(id = kind, at = at, kind = kind, label = "USD 4321", detail = "USD 4321", sourceConversationId = "other")
        }
        val rows = journeyEntries(events, listOf(paid.copy(amount = "4321")), false)
        assertEquals(listOf("a:stage"), rows.map { it.key })
        assertEquals("Lead stage updated", Activity(rows[0]).label)
        assertNull(Activity(rows[0]).sourceConversationId)
        assertFalse(rows.toString().contains("4321"))
        assertTrue(journeyEntries(events, listOf(paid), true).toString().contains("4321"))
    }

    @Test fun onlyTheLinkedReporterCanSeeTheOrderInAnotherThreadOfTheSamePerson() {
        val row = PaymentEvidence(person = "a", conversationId = "buyer", order = "BH-42", reports = listOf(PaymentReport(conversationId = "reporter")))
        val lists = splitEvidence(listOf(row))
        assertEquals(listOf(row), threadEvidence(lists, "reporter", "a"))
        assertEquals(emptyList<PaymentEvidence>(), threadEvidence(lists, "other", "a"))
        assertEquals(emptyList<PaymentEvidence>(), threadEvidence(lists, "reporter", "b"))
    }

    @Test fun anEnquiryStaysVisibleToRestrictedStaffWithoutRevealingItsHubCustomerLink() {
        val enquiry = ActivityEvent(id = "enquiry", kind = "website_handoff", detail = "ENQ-0123456789ABCDEF",
            label = "Website enquiry linked", at = at, hubCustomerId = 177)
        val restricted = Activity(journeyEntries(listOf(enquiry), emptyList(), false)[0])
        val allowed = Activity(journeyEntries(listOf(enquiry), emptyList(), true)[0])
        assertEquals(enquiry.detail, restricted.detail)
        assertNull(restricted.hubCustomerId)
        assertEquals(177L, allowed.hubCustomerId)
    }

    @Test fun aRestrictedEnquiryKeepsOnlyAWellFormedReferenceAndChat() {
        val enquiry = ActivityEvent(id = "e", kind = "website_handoff", label = "x", detail = "call 0712345678",
            sourceConversationId = "not-a-uuid", at = at)
        val shown = Activity(journeyEntries(listOf(enquiry), emptyList(), false)[0])
        assertNull(shown.detail)
        assertNull(shown.sourceConversationId)
        val uuid = "0f8fad5b-d9cb-469f-a165-70867728950e"
        assertEquals(uuid, Activity(journeyEntries(listOf(enquiry.copy(sourceConversationId = uuid)), emptyList(), false)[0]).sourceConversationId)
    }

    @Test fun aHubOrderOfTheVerifiedCustomerIsItsOwnEntryBesideTheEnquiry() {
        val enquiry = ActivityEvent(id = "web-handoff-1", kind = "website_handoff", label = "Website enquiry linked",
            detail = "ENQ-76EE9851E37E438D", hubCustomerId = 177, at = "2026-12-10T08:00:00+00:00")
        val order = ActivityEvent(id = "hub-ord-692", kind = "order", label = "Order completed · paid", detail = "1 item — KES 4,500",
            hubOrderId = 692, hubOrderNumber = "BH-1VXJ7IID", at = "2026-12-11T09:30:00+00:00")
        val rows = journeyEntries(listOf(order, enquiry), emptyList())
        assertEquals(listOf("a:web-handoff-1", "a:hub-ord-692"), rows.map { it.key })
        assertEquals(692L, Activity(rows[1]).hubOrderId)
        assertEquals("https://hub.bethanyhouse.co.ke/handoff/orders/692", hubRecordHref(HubRecord.Order, Activity(rows[1]).hubOrderId))
        assertNull(Activity(rows[0]).hubOrderId)
        // without order access the order entry, its number and its amount are gone
        val hidden = journeyEntries(listOf(order, enquiry), emptyList(), false)
        assertEquals(listOf("a:web-handoff-1"), hidden.map { it.key })
        assertFalse(Regex("692|BH-1VXJ7IID|4,500|177").containsMatchIn(hidden.toString()))
    }

    @Test fun theLedgerDecodesTheServersShape() {
        val r = NeemaJson.decodeFromString(ActivityResponse.serializer(),
            """{"orders_visible":true,"events":[{"id":"hub-ord-1","kind":"order","label":"Order","at":null,"hub_order_id":692,"hub_order_number":"BH-1","hub_customer_id":"177","actor":"neema","level":"customer","count":2,"source_conversation_id":"s"}]}""")
        assertEquals(true, r.ordersVisible)
        val e = r.events.single()
        assertEquals(692L, e.hubOrderId)
        assertNull(e.hubCustomerId)
        assertEquals("BH-1", e.hubOrderNumber)
        assertEquals(2, e.count)
        assertEquals("s", e.sourceConversationId)
        assertNull(NeemaJson.decodeFromString(ActivityResponse.serializer(), """{"events":[]}""").ordersVisible)
    }
}
