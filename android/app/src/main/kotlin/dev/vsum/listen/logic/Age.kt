package dev.vsum.listen.logic

import java.time.Duration
import java.time.Instant
import java.time.LocalDate
import java.time.OffsetDateTime
import java.time.ZoneOffset
import java.time.format.DateTimeParseException

private val YYYYMMDD = Regex("""\d{8}""")

/** The publish day as an instant: 00:00 UTC of the YYYYMMDD date; null for null/garbage/invalid dates. */
fun publishedInstant(yyyymmdd: String?): Instant? {
    if (yyyymmdd == null || !YYYYMMDD.matches(yyyymmdd)) return null
    return try {
        LocalDate.of(yyyymmdd.substring(0, 4).toInt(), yyyymmdd.substring(4, 6).toInt(), yyyymmdd.substring(6, 8).toInt())
            .atStartOfDay(ZoneOffset.UTC).toInstant()
    } catch (e: DateTimeParseException) {
        null
    } catch (e: java.time.DateTimeException) {
        null
    }
}

/** An ISO-8601 instant (`2026-08-19T17:45:00Z` or with an offset) as an Instant; null for null/garbage. */
fun isoInstant(iso: String?): Instant? {
    if (iso.isNullOrBlank()) return null
    return try {
        OffsetDateTime.parse(iso).toInstant()
    } catch (e: DateTimeParseException) {
        try {
            Instant.parse(iso)
        } catch (e2: DateTimeParseException) {
            null
        }
    }
}

/**
 * The best publication instant: the server's full [publishedAt] (v10 manifest `published_at`) when it parses,
 * else the day-only [published] at 00:00 UTC (up to 24 h too old), else null.
 */
fun publishedInstant(published: String?, publishedAt: String?): Instant? = isoInstant(publishedAt) ?: publishedInstant(published)

/**
 * "just now" / "Nm ago" (< 1 h), "Nh ago" (< 24 h), "Nd ago" (< 14 d), "Nw ago" (< 8 weeks),
 * "Nmo ago" (< 12 months of 30 days), "Ny ago". Null when neither [publishedAt] (ISO instant) nor
 * [published] (YYYYMMDD) is usable.
 */
fun ageLabel(published: String?, publishedAt: String? = null, now: Instant = Instant.now()): String? {
    val then = publishedInstant(published, publishedAt) ?: return null
    val d = Duration.between(then, now).let { if (it.isNegative) Duration.ZERO else it }
    val minutes = d.toMinutes()
    val hours = d.toHours()
    val days = d.toDays()
    return when {
        minutes < 1 -> "just now"
        minutes < 60 -> "${minutes}m ago"
        hours < 24 -> "${hours}h ago"
        days < 14 -> "${days}d ago"
        days < 8 * 7 -> "${days / 7}w ago"
        days < 12 * 30 -> "${days / 30}mo ago"
        else -> "${days / 365}y ago"
    }
}
