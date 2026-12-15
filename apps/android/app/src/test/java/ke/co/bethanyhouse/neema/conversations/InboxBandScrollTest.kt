package ke.co.bethanyhouse.neema.conversations

import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.nestedscroll.NestedScrollSource
import ke.co.bethanyhouse.neema.feature.conversations.InboxBandScroll
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class InboxBandScrollTest {
    private var canScrollBackward = true
    private var folded = false
    private val connection = InboxBandScroll(8f, { canScrollBackward }) { folded = it }

    private fun drag(consumed: Float, available: Float = 0f) {
        val taken = connection.onPostScroll(Offset(0f, consumed), Offset(0f, available), NestedScrollSource.UserInput)
        assertEquals(Offset.Zero, taken)
    }

    @Test fun foldsAfterRealDownwardMovementAndReopensWhileStillAwayFromTop() {
        drag(-5f)
        assertFalse(folded)
        drag(-4f)
        assertTrue(folded)
        drag(4f)
        assertTrue(folded)
        drag(5f)
        assertFalse(folded)
    }

    @Test fun ignoresUnconsumedDragAndResetsAtTheTop() {
        drag(0f, -100f)
        assertFalse(folded)
        drag(-9f)
        assertTrue(folded)
        drag(3f)
        canScrollBackward = false
        drag(0f, 100f)
        assertFalse(folded)
        canScrollBackward = true
        drag(-8f)
        assertTrue(folded)
    }
}
