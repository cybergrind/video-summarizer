package dev.vsum.listen

import dev.vsum.listen.logic.formatCompact
import dev.vsum.listen.logic.formatPublished
import dev.vsum.listen.logic.viewsRatio
import dev.vsum.listen.sync.mergeManifest
import dev.vsum.listen.model.parseManifest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class ViewsMeterTest {
    @Test
    fun compactCounts() {
        assertEquals("0", formatCompact(0))
        assertEquals("999", formatCompact(999))
        assertEquals("1.0k", formatCompact(1_000))
        assertEquals("1.5k", formatCompact(1_499))
        assertEquals("64k", formatCompact(64_321))
        assertEquals("999k", formatCompact(999_499))
        assertEquals("1.2M", formatCompact(1_234_567))
        assertEquals("12M", formatCompact(12_345_678))
        assertEquals("1.0B", formatCompact(1_000_000_000))
        assertNull(formatCompact(null))
    }

    @Test
    fun ratioAgainstMaxInQueue() {
        assertEquals(0.5f, viewsRatio(50, 100), 1e-6f)
        assertEquals(1f, viewsRatio(100, 100), 1e-6f)
        assertEquals(0f, viewsRatio(null, 100), 1e-6f)
        assertEquals(0f, viewsRatio(10, 0), 1e-6f)
        assertEquals(0f, viewsRatio(10, null), 1e-6f)
    }

    @Test
    fun publishedShortDate() {
        assertEquals("19 Aug", formatPublished("20260819"))
        assertEquals("1 Jan", formatPublished("20260101"))
        assertNull(formatPublished(null))
        assertNull(formatPublished("garbage"))
    }

    @Test
    fun mergeCarriesViewsAndPublished() {
        val m = parseManifest("""[{"id":"x","path":"p","run":"r","title":"t","audio_url":"a","transcript_url":"b","summary_url":"c","views":7,"published":"20260819","channel":"DW"}]""")
        val item = mergeManifest(emptyList(), m).single()
        assertEquals(7L, item.views)
        assertEquals("20260819", item.published)
        assertEquals("DW", item.channel)
    }
}
