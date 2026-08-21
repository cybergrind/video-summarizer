package dev.vsum.listen

import dev.vsum.listen.logic.QueueSort
import dev.vsum.listen.logic.SortMode
import dev.vsum.listen.logic.SortScrollReset
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** The queue scrolls to the top once per sort change, and only after the list ordered by that sort has been delivered. */
class ScrollResetTest {
    private val priority = QueueSort()
    private val rating = QueueSort(SortMode.RATING)

    @Test
    fun firstCompositionAndPlainRefreshesDoNotScroll() {
        val reset = SortScrollReset()
        assertFalse(reset.consume(priority))   // restoring the screen keeps its position
        assertFalse(reset.consume(priority))   // a sync refresh re-delivers the same sort
    }

    @Test
    fun sortChangeScrollsExactlyOnceAfterItsListArrives() {
        val reset = SortScrollReset()
        reset.onSortChanged(rating)
        assertFalse(reset.consume(priority))   // the old list is still showing: too early
        assertTrue(reset.consume(rating))      // the re-ordered list composed: scroll now
        assertFalse(reset.consume(rating))     // the next data refresh under the same sort must not jump
    }

    @Test
    fun reversingTheSameModeCountsAsAChange() {
        val reset = SortScrollReset()
        val reversed = QueueSort(SortMode.PRIORITY, reversed = true)
        reset.onSortChanged(reversed)
        assertFalse(reset.consume(priority))
        assertTrue(reset.consume(reversed))
        assertFalse(reset.consume(reversed))
    }
}
