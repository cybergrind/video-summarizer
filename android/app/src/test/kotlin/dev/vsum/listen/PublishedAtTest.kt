package dev.vsum.listen

import dev.vsum.listen.data.ITEMS_V10_SQL
import dev.vsum.listen.data.MIGRATION_9_10
import dev.vsum.listen.logic.QueueSort
import dev.vsum.listen.logic.SortMode
import dev.vsum.listen.logic.ageLabel
import dev.vsum.listen.logic.publishedInstant
import dev.vsum.listen.logic.queueOrder
import dev.vsum.listen.model.parseManifest
import dev.vsum.listen.sync.mergeManifest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.Instant

/** v10: the manifest's `published_at` (full ISO instant) replaces the day-only `published` for ages and the AGE sort. */
class PublishedAtTest {
    private fun at(iso: String) = Instant.parse(iso)

    @Test
    fun fullTimestampGivesSubDayAgesInsteadOfMidnightAnchoring() {
        val now = at("2026-08-20T12:00:00Z")
        assertEquals("1h ago", ageLabel("20260820", "2026-08-20T10:30:00Z", now))
        assertEquals("12h ago", ageLabel("20260820", null, now))                        // day only: midnight UTC
        assertEquals("25m ago", ageLabel(null, "2026-08-20T11:35:00Z", now))            // no day at all
        assertEquals("1d ago", ageLabel("20260819", "2026-08-19T11:00:00+00:00", now))  // offset form parses too
        assertEquals(at("2026-08-20T10:30:00Z"), publishedInstant("20260820", "2026-08-20T10:30:00Z"))
    }

    @Test
    fun garbageTimestampFallsBackToTheDayAndThenToNothing() {
        val now = at("2026-08-20T12:00:00Z")
        assertEquals("12h ago", ageLabel("20260820", "not-a-date", now))
        assertNull(ageLabel(null, "not-a-date", now))
        assertNull(ageLabel(null, "", now))
        assertEquals("just now", ageLabel(null, "2026-08-21T00:00:00Z", now)) // clock skew: never negative
    }

    @Test
    fun manifestParsesPublishedAtAndMergeKeepsIt() {
        val items = parseManifest(
            """[{"id":"x","path":"p","run":"r","title":"t","audio_url":"a","transcript_url":"b","summary_url":"c",
               "published":"20260819","published_at":"2026-08-19T17:45:00+00:00"},
              {"id":"y","path":"p","run":"r","title":"t","audio_url":"a","transcript_url":"b","summary_url":"c","published":"20260818"}]""",
        )
        assertEquals("2026-08-19T17:45:00+00:00", items[0].publishedAt)
        assertNull(items[1].publishedAt)
        val merged = mergeManifest(emptyList(), items)
        assertEquals("2026-08-19T17:45:00+00:00", merged[0].publishedAt)
        assertEquals("20260819", merged[0].published)
        assertNull(merged[1].publishedAt)
    }

    @Test
    fun ageSortUsesTheInstantSoSameDayItemsOrderByTime() {
        val items = listOf(
            item("morning").copy(published = "20260820", publishedAt = "2026-08-20T06:00:00Z"),
            item("evening").copy(published = "20260820", publishedAt = "2026-08-20T18:00:00Z"),
            item("day-only").copy(published = "20260820"),
            item("older").copy(published = "20260819", publishedAt = "2026-08-19T23:00:00Z"),
            item("unknown"),
        )
        assertEquals(listOf("evening", "morning", "day-only", "older", "unknown"), queueOrder(items, QueueSort(SortMode.AGE)).map { it.id })
        assertEquals(listOf("older", "day-only", "morning", "evening", "unknown"), queueOrder(items, QueueSort(SortMode.AGE, reversed = true)).map { it.id })
    }

    @Test
    fun migrationAddsNullablePublishedAtColumn() {
        assertEquals(9, MIGRATION_9_10.startVersion)
        assertEquals(10, MIGRATION_9_10.endVersion)
        assertTrue(Regex("""ADD COLUMN publishedAt TEXT\s*$""").containsMatchIn(ITEMS_V10_SQL))
    }
}
