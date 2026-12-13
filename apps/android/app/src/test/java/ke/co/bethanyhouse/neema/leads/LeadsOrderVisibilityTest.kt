package ke.co.bethanyhouse.neema.leads

import ke.co.bethanyhouse.neema.core.net.NeemaJson
import ke.co.bethanyhouse.neema.feature.leads.Lead
import ke.co.bethanyhouse.neema.feature.leads.buildBoard
import kotlinx.serialization.builtins.ListSerializer
import org.junit.Assert.*
import org.junit.Test

/** #441: a viewer without order access gets leads without `total_spent`, and no money is shown. */
class LeadsOrderVisibilityTest {
    private fun decode(json: String) = NeemaJson.decodeFromString(ListSerializer(Lead.serializer()), json)

    @Test fun leadsWithoutTotalSpentHideThePipelineMoney() {
        val leads = decode("""[{"id":"a","lead_stage":"won","total_orders":2},{"id":"b","lead_stage":"new"}]""")
        assertTrue(leads.all { it.totalSpent == null })
        val board = buildBoard(leads, leads, emptyList())
        assertFalse(board.moneyVisible)
        assertEquals(0.0, board.wonValue, 0.0)
    }

    @Test fun oneLeadWithoutMoneyHidesTheTotalsAndAnEmptyBoardShowsNone() {
        val mixed = decode("""[{"id":"a","lead_stage":"won","total_spent":500},{"id":"b","lead_stage":"new"}]""")
        assertFalse(buildBoard(mixed, mixed, emptyList()).moneyVisible)
        assertFalse(buildBoard(emptyList(), emptyList(), emptyList()).moneyVisible)
        val all = decode("""[{"id":"a","lead_stage":"won","total_spent":500},{"id":"b","lead_stage":"new","total_spent":0}]""")
        val board = buildBoard(all, all, emptyList())
        assertTrue(board.moneyVisible)
        assertEquals(500.0, board.wonValue, 0.0)
    }
}
