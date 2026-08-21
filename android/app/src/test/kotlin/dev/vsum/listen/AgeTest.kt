package dev.vsum.listen

import dev.vsum.listen.logic.ageLabel
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import java.time.Instant

/** `published` is a YYYYMMDD day; its instant is 00:00 UTC of that day, so sub-day buckets only show on the publish day. */
class AgeTest {
    private fun at(iso: String) = Instant.parse(iso)

    @Test
    fun subHourBuckets() {
        assertEquals("just now", ageLabel("20260820", now = at("2026-08-20T00:00:30Z")))
        assertEquals("5m ago", ageLabel("20260820", now = at("2026-08-20T00:05:10Z")))
        assertEquals("59m ago", ageLabel("20260820", now = at("2026-08-20T00:59:59Z")))
    }

    @Test
    fun hoursBucket() {
        assertEquals("1h ago", ageLabel("20260820", now = at("2026-08-20T01:00:00Z")))
        assertEquals("23h ago", ageLabel("20260820", now = at("2026-08-20T23:59:00Z")))
    }

    @Test
    fun daysBucket() {
        assertEquals("1d ago", ageLabel("20260819", now = at("2026-08-20T00:00:00Z")))
        assertEquals("13d ago", ageLabel("20260807", now = at("2026-08-20T12:00:00Z")))
    }

    @Test
    fun weeksBucket() {
        assertEquals("2w ago", ageLabel("20260806", now = at("2026-08-20T00:00:00Z")))   // 14 days
        assertEquals("7w ago", ageLabel("20260626", now = at("2026-08-20T00:00:00Z")))   // 55 days
    }

    @Test
    fun monthsBucket() {
        assertEquals("2mo ago", ageLabel("20260620", now = at("2026-08-20T00:00:00Z")))  // 61 days >= 8 weeks
        assertEquals("11mo ago", ageLabel("20250905", now = at("2026-08-20T00:00:00Z")))
    }

    @Test
    fun yearsBucket() {
        assertEquals("1y ago", ageLabel("20250820", now = at("2026-08-20T00:00:00Z")))
        assertEquals("3y ago", ageLabel("20230101", now = at("2026-08-20T00:00:00Z")))
    }

    @Test
    fun nullGarbageAndFutureShowNothing() {
        val now = at("2026-08-20T00:00:00Z")
        assertNull(ageLabel(null, now = now))
        assertNull(ageLabel("", now = now))
        assertNull(ageLabel("garbage", now = now))
        assertNull(ageLabel("2026-08-20", now = now))
        assertNull(ageLabel("20261399", now = now))
        assertEquals("just now", ageLabel("20260821", now = now)) // clock skew: never negative
    }
}
