package ke.co.bethanyhouse.neema.customer

import ke.co.bethanyhouse.neema.core.net.NeemaJson
import ke.co.bethanyhouse.neema.feature.conversations.customer.*
import org.junit.Assert.*
import org.junit.Test

/** CustomerSidebar.tsx's Insights figures (#407) and order visibility (#441). */
class ProfileInsightsTest {
    private fun profile(json: String) = NeemaJson.decodeFromString(CustomerProfile.serializer(), json)

    @Test fun ordersShowOnlyWithAccessAndWhenTheServerAllows() {
        val p = profile("""{"id":"u"}""")
        assertTrue(showOrders(true, p))
        assertFalse(showOrders(false, p))
        assertFalse(showOrders(true, profile("""{"id":"u","orders_visible":false}""")))
        assertTrue(showOrders(true, profile("""{"id":"u","orders_visible":true}""")))
    }

    @Test fun collectedAndOpenMoneyStayPerCurrency() {
        val p = profile("""{"id":"u","orders_listed":5,"purchase_history":{"status":"ok","source":"hub",
            "collected":[{"currency":"KES","amount":12500,"orders":2},{"currency":"USD","amount":"40.50","orders":1}],
            "open":[{"currency":"KES","amount":3000,"orders":1,"balance_unknown_orders":1,"balance_unknown_order_total":4500}],
            "cancelled_orders":2}}""")
        val rows = purchaseSummaryRows(p, 3, 0.0, null).associate { it.label to it.value }
        assertEquals("KES 12,500 · 2\nUSD 40.5 · 1", rows["Collected (paid, of 5 listed)"])
        assertEquals("KES 3,000 · 1 + 1 part-paid, balance not known (order total KES 4,500)", rows["Open balance (unpaid)"])
        assertEquals("2", rows["Cancelled (not counted)"])
        assertNull(rows.keys.firstOrNull { it.startsWith("Paid (") })
    }

    @Test fun anOpenLineWithOnlyUnknownBalancesNamesThemAlone() {
        val p = profile("""{"id":"u","purchase_history":{"status":"ok","collected":[],"open":[{"currency":"KES","amount":0,"orders":0,"balance_unknown_orders":2,"balance_unknown_order_total":9000}]}}""")
        val rows = purchaseSummaryRows(p, 0, 0.0, null).associate { it.label to it.value }
        assertEquals("—", rows["Collected (paid, of 0 listed)"])
        assertEquals("2 part-paid, balance not known (order total KES 9,000)", rows["Open balance (unpaid)"])
        assertFalse(rows.containsKey("Cancelled (not counted)"))
    }

    @Test fun withoutTheShopsHistoryThePaidUnpaidSplitRemains() {
        val p = profile("""{"id":"u","paid_orders":2,"paid_spent":5000,"unpaid_orders":1,"unpaid_spent":700,"orders_listed":3}""")
        val rows = purchaseSummaryRows(p, 3, 5700.0, null).associate { it.label to it.value }
        assertEquals("2 · KES 5,000", rows["Paid (of 3 listed)"])
        assertEquals("1 · KES 700", rows["Unpaid / open"])
        assertEquals("KES 1,900", rows["Avg order value"])
    }

    @Test fun noticesSayHowSureTheHistoryIs() {
        assertEquals(emptyList<Pair<String, Boolean>>(), purchaseNotices(null))
        val n = purchaseNotices(PurchaseHistory(status = "unavailable", unverifiedNumbers = 1, partial = true))
        assertEquals(3, n.size)
        assertTrue(n[0].first.startsWith("The shop's purchase history could not be read"))
        assertTrue(n.all { it.second })
        assertEquals(listOf("No purchases on the shop's record under this customer's number." to false), purchaseNotices(PurchaseHistory(status = "none")))
    }
}
