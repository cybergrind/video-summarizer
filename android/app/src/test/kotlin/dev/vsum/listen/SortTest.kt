package dev.vsum.listen

import dev.vsum.listen.logic.QueueSort
import dev.vsum.listen.logic.SortMode
import dev.vsum.listen.logic.playlistFor
import dev.vsum.listen.logic.queueOrder
import org.junit.Assert.assertEquals
import org.junit.Test

class SortTest {
    private val items = listOf(
        item("p2", priority = 2).copy(rating = 7, published = "20260810"),
        item("p1", priority = 1).copy(rating = null, published = "20260801"),
        item("u-new", run = "2026-08-20").copy(rating = 10, published = "20260819"),
        item("u-old", run = "2026-08-10").copy(rating = 3, published = null),
    )

    @Test
    fun priorityIsTheDefaultAndReverseFlipsItWithUnrankedStillLast() {
        assertEquals(listOf("p1", "p2", "u-new", "u-old"), queueOrder(items).map { it.id })
        assertEquals(queueOrder(items), queueOrder(items, QueueSort()))
        assertEquals(listOf("p2", "p1", "u-old", "u-new"), queueOrder(items, QueueSort(SortMode.PRIORITY, reversed = true)).map { it.id })
    }

    @Test
    fun ratingHighestFirstUnratedLastTiesFallBackToPriorityOrder() {
        val byRating = queueOrder(items + item("p0", priority = 0).copy(rating = 7), QueueSort(SortMode.RATING))
        assertEquals(listOf("u-new", "p0", "p2", "u-old", "p1"), byRating.map { it.id })
        assertEquals(listOf("u-old", "p0", "p2", "u-new", "p1"), queueOrder(items + item("p0", priority = 0).copy(rating = 7), QueueSort(SortMode.RATING, reversed = true)).map { it.id })
    }

    @Test
    fun ageNewestFirstUnknownDateLast() {
        assertEquals(listOf("u-new", "p2", "p1", "u-old"), queueOrder(items, QueueSort(SortMode.AGE)).map { it.id })
        assertEquals(listOf("p1", "p2", "u-new", "u-old"), queueOrder(items, QueueSort(SortMode.AGE, reversed = true)).map { it.id })
    }

    @Test
    fun playlistFollowsTheChosenSortAndSortRoundTripsThroughItsKey() {
        assertEquals(listOf("u-new", "p2", "u-old", "p1"), playlistFor(items, "u-new", QueueSort(SortMode.RATING))!!.items.map { it.id })
        listOf(QueueSort(), QueueSort(SortMode.RATING, true), QueueSort(SortMode.AGE)).forEach { assertEquals(it, QueueSort.parse(it.key)) }
        assertEquals(QueueSort(), QueueSort.parse(null))
        assertEquals(QueueSort(), QueueSort.parse("nonsense"))
    }

    @Test
    fun addedNewestFirstBlankLastTiesByPriority() {
        val added = listOf(
            item("a-mid", priority = 1).copy(addedAt = "2026-08-20T10:00:00Z"),
            item("a-new").copy(addedAt = "2026-08-21T09:00:00Z"),
            item("a-none", priority = 0).copy(addedAt = ""),
            item("same-p2", priority = 2).copy(addedAt = "2026-08-19T08:00:00Z"),
            item("same-p1", priority = 1).copy(addedAt = "2026-08-19T08:00:00Z"),
        )
        assertEquals(listOf("a-new", "a-mid", "same-p1", "same-p2", "a-none"), queueOrder(added, QueueSort(SortMode.ADDED)).map { it.id })
        assertEquals(listOf("same-p1", "same-p2", "a-mid", "a-new", "a-none"), queueOrder(added, QueueSort(SortMode.ADDED, reversed = true)).map { it.id })
        assertEquals(QueueSort(SortMode.ADDED, reversed = true), QueueSort.parse("added:rev"))
        assertEquals("added:rev", QueueSort(SortMode.ADDED, reversed = true).key)
    }
}
