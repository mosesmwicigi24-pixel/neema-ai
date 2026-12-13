package ke.co.bethanyhouse.neema.customer

import ke.co.bethanyhouse.neema.core.model.PaymentEvidence
import ke.co.bethanyhouse.neema.core.model.PaymentReport
import ke.co.bethanyhouse.neema.core.model.PaymentReviewPage
import ke.co.bethanyhouse.neema.core.net.NeemaJson
import ke.co.bethanyhouse.neema.feature.conversations.customer.*
import org.junit.Assert.*
import org.junit.Test

/** Mirrors apps/web/tests/inboxEvidence.test.mjs case for case. */
class InboxEvidenceTest {
    private val base = "https://hub.bethanyhouse.co.ke"
    private val claim = PaymentEvidence(person = "one", reference = "BH-42", at = "2026-12-08T08:00:00Z")
    private val paid = PaymentEvidence(person = "one", order = "BH-42", at = "2026-12-08T09:00:00Z")

    @Test fun onlyASubsequentStaffConfirmationOfTheMatchingOrderClearsAClaim() {
        assertEquals(EvidenceLists(pending = emptyList(), paid = listOf(paid)), splitEvidence(listOf(claim, paid)))
        for (other in listOf(paid.copy(person = "two"), paid.copy(order = "BH-420"), paid.copy(at = "2026-12-08T07:59:00Z"))) {
            assertEquals(listOf(claim), splitEvidence(listOf(claim, other)).pending)
        }
    }

    @Test fun theSamePersonCanHaveAPaidOrderAndAnUnmatchedClaim() {
        val unmatched = claim.copy(reference = null)
        val other = claim.copy(reference = "BH-41")
        assertEquals(EvidenceLists(pending = listOf(unmatched, other), paid = listOf(paid)),
            splitEvidence(listOf(unmatched, claim, paid, other)))
    }

    @Test fun verifiedOffPageOrdersRetainTheirReportLinksWhenHistoryLoads() {
        val first = paid.copy(hubId = 42, reports = listOf(PaymentReport(claimId = "one")))
        assertEquals(EvidenceLists(paid = listOf(first), pending = emptyList()), splitEvidence(listOf(first, paid.copy(hubId = 42))))
    }

    @Test fun neverInferStaffConfirmationForOfflineOrPartialClaimsFromAnOlderPage() {
        for (state in listOf("partial", "unavailable")) {
            val row = claim.copy(claimId = "one", reviewState = state)
            assertEquals(listOf(row), splitEvidence(listOf(row, paid)).pending)
        }
        for (state in listOf("cancelled", "refunded")) {
            assertEquals(EvidenceLists(paid = emptyList(), pending = emptyList()), splitEvidence(listOf(claim.copy(reviewState = state))))
        }
    }

    @Test fun staffSeeIndependentPaymentAndFulfilmentStates() {
        assertEquals("Fully paid", hubStatus(paid.copy(fulfillment = "Processing")))
        assertEquals("Awaiting confirmation", hubStatus(claim.copy(fulfillment = "Shipped")))
        assertEquals("Order not linked", hubStatus(claim.copy(reference = null)))
        mapOf("partial" to "Part paid", "refunded" to "Refunded", "cancelled" to "Cancelled",
            "unavailable" to "Check unavailable", "awaiting" to "Awaiting confirmation").forEach { (state, label) ->
            assertEquals(label, hubStatus(paid.copy(reviewState = state)))
            assertEquals(2, dispatchPriority(paid.copy(reviewState = state)))
        }
        val order = listOf("Dispatched", "Ready", "Shipped", "Processing", "Delivered", "Completed")
            .map { paid.copy(fulfillment = it) }.sortedBy { dispatchPriority(it) }
        assertEquals(listOf("Ready", "Processing", "Dispatched", "Shipped", "Delivered", "Completed"), order.map { it.fulfillment })
    }

    @Test fun aTillReceiptOpensItsExactStaffOrderRegardlessOfBasketSize() {
        for (n in listOf(0, 1, 20, 45)) {
            val sale = paid.copy(order = "POS-261208-A9", hubId = 731, products = List(n) { "3 × Tray" })
            assertEquals("$base/handoff/orders/731", hubReceiptHref(sale))
            assertEquals("$base/handoff/orders/732", hubReceiptHref(sale.copy(hubId = 732)))
        }
    }

    /** The web's invalid ids arrive as JSON here: each one decodes to no id, so no link. */
    private fun decoded(hubId: String) =
        NeemaJson.decodeFromString(PaymentEvidence.serializer(), """{"person":"one","order":"BH-42","at":"2026-12-08T09:00:00Z","hub_id":$hubId}""")

    @Test fun aReportOrAnInvalidHubIdNeverGeneratesAReceiptLink() {
        for (hubId in listOf("null", "0", "-1", "1.2", "\"12/other\"", "\"177\"", "9007199254740992"))
            assertNull(hubId, hubReceiptHref(decoded(hubId)))
        assertEquals(42L, decoded("42").hubId)
        assertNull(hubReceiptHref(paid))
        assertNull(hubReceiptHref(claim.copy(hubId = 42)))
        assertNull(hubReceiptHref(paid.copy(order = " ", hubId = 42)))
        for (state in listOf("partial", "awaiting", "unavailable", "cancelled", "refunded"))
            assertNull(hubReceiptHref(paid.copy(hubId = 42, reviewState = state)))
    }

    @Test fun verifiedPendingOrdersOpenInHubWithoutImplyingAReceipt() {
        for (state in listOf("awaiting", "partial", "cancelled", "refunded")) {
            val row = claim.copy(hubId = 42, reviewState = state)
            assertEquals(hubReceiptHref(paid.copy(hubId = 42)), hubOrderHref(row))
            assertNull(hubReceiptHref(row))
        }
        for (row in listOf(claim.copy(hubId = 42), claim.copy(hubId = 42, reviewState = "unavailable"),
            claim.copy(reviewState = "partial"), PaymentEvidence(hubId = 42, reviewState = "awaiting")))
            assertNull(hubOrderHref(row))
    }

    @Test fun activityLinksGoOnlyToTheExactKnownHubRecord() {
        assertEquals("$base/admin/sales/customers/177", hubRecordHref(HubRecord.Customer, 177))
        assertEquals("$base/handoff/orders/731", hubRecordHref(HubRecord.Order, 731))
        for (invalid in listOf(null, -1L, 0L, 9_007_199_254_740_992L)) {
            assertNull(hubRecordHref(HubRecord.Customer, invalid))
            assertNull(hubRecordHref(HubRecord.Order, invalid))
        }
    }

    // ── Beyond the web tests: the desk's formatting, search and sort ──

    @Test fun amountsGroupTheHubsExactDecimalWithoutAFloat() {
        assertEquals("KES 4,500", evidenceAmount("KES", "4500.00"))
        assertEquals("USD 1,234,567.5", evidenceAmount("USD", "1234567.5"))
        assertEquals("KES 12,345,678,901,234,567.89", evidenceAmount("KES", "12345678901234567.89"))
        assertEquals("Amount unavailable", evidenceAmount(null, "1"))
        assertEquals("Amount unavailable", evidenceAmount("KES", null))
    }

    @Test fun searchReadsNamesOrdersQuotesAndTheHubStatus() {
        val row = claim.copy(name = "Mary", quote = "I have paid", channel = "whatsapp",
            reports = listOf(PaymentReport(claimId = "c", quote = "sent via mpesa")))
        assertTrue(evidenceMatches(row, "mary"))
        assertTrue(evidenceMatches(row, "MPESA"))
        assertTrue(evidenceMatches(row, "awaiting"))
        assertTrue(evidenceMatches(row, ""))
        assertFalse(evidenceMatches(row, "zzz"))
        assertFalse(evidenceMatches(row, "", channel = "messenger"))
    }

    @Test fun sortingFollowsTheDesksCycle() {
        val a = paid.copy(fulfillment = "Shipped", at = "2026-12-08T10:00:00Z")
        val b = paid.copy(fulfillment = "Ready", at = "2026-12-08T08:00:00Z")
        val c = paid.copy(fulfillment = "Processing", at = "2026-12-08T09:00:00Z")
        assertEquals(listOf(b, c, a), sortEvidence(listOf(a, b, c), PaymentSort.Dispatch))
        assertEquals(listOf(a, c, b), sortEvidence(listOf(a, b, c), PaymentSort.Newest))
        assertEquals(listOf(b, c, a), sortEvidence(listOf(a, b, c), PaymentSort.Oldest))
        assertEquals(PaymentSort.Dispatch, PaymentSort.Oldest.next(paid = true))
        assertEquals(PaymentSort.Newest, PaymentSort.Oldest.next(paid = false))
    }

    @Test fun aPageDecodesTheServersShape() {
        val page = NeemaJson.decodeFromString(PaymentReviewPage.serializer(),
            """{"items":[{"person":"p","conversation_id":"c","channel":"whatsapp","at":"2026-12-08T08:00:00Z","claim_id":"x","review_state":"partial","confirmed_amount":"100.00","balance":"50.00","reports":[{"claim_id":"x","conversation_id":"c","at":"2026-12-08T08:00:00Z","quote":"paid"}]}],"incomplete":true,"unchecked":3,"before":991}""")
        assertEquals(1, page.items.size)
        assertEquals("Part paid", hubStatus(page.items[0]))
        assertEquals(3, page.unchecked)
        assertEquals(991L, page.before)
        assertTrue(page.incomplete)
    }
}
