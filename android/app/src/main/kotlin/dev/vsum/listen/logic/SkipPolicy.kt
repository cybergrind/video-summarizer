package dev.vsum.listen.logic

import dev.vsum.listen.model.Segment

/** Categories skipped out of the box; the rest (intro/outro/preview/filler) are opt-in. */
val DEFAULT_SKIP_CATEGORIES = setOf("sponsor", "selfpromo", "interaction")

/** "Mark ad" without an explicit span covers this much before the mark (mirrors segments.USER_MARK_BACK_S). */
const val USER_MARK_BACK_S = 60.0

/** Seeks within this window after an auto-skip are the user's (e.g. seeking back into / past the ad): no re-skip. */
const val SKIP_GRACE_MS = 2_000L

sealed interface SkipDecision {
    data class Skip(val toS: Double, val segment: Segment) : SkipDecision
    data object None : SkipDecision
}

/**
 * Pure rule: at [positionS], is there an enabled segment to jump over? A segment is "inside" when start <= pos < end;
 * segments in [alreadySkipped] (this playback) are never skipped twice so a deliberate seek back into one is honoured.
 */
fun skipDecision(positionS: Double, segments: List<Segment>, enabled: Set<String>, alreadySkipped: Set<Segment>): SkipDecision {
    val hit = segments.firstOrNull { it.category in enabled && it !in alreadySkipped && positionS >= it.startS && positionS < it.endS }
        ?: return SkipDecision.None
    return SkipDecision.Skip(hit.endS, hit)
}

/** Per-playback state around [skipDecision]: the skipped set and the grace window after the last skip. */
class SkipTracker {
    private val skipped = mutableSetOf<Segment>()
    private var lastSkipAtMs: Long? = null

    fun tick(positionS: Double, segments: List<Segment>, enabled: Set<String>, nowMs: Long = System.currentTimeMillis()): SkipDecision {
        lastSkipAtMs?.let { if (nowMs - it < SKIP_GRACE_MS) return SkipDecision.None }
        val d = skipDecision(positionS, segments, enabled, skipped)
        if (d is SkipDecision.Skip) { skipped += d.segment; lastSkipAtMs = nowMs }
        return d
    }

    /** New media item: nothing has been skipped in it yet. */
    fun reset() { skipped.clear(); lastSkipAtMs = null }
}

fun adCount(segments: List<Segment>, enabled: Set<String>): Int = segments.count { it.category in enabled }

/** Queue-row caption: "2 ads" / "1 ad", null when nothing would be skipped. */
fun adCaption(segments: List<Segment>, enabled: Set<String>): String? =
    when (val n = adCount(segments, enabled)) { 0 -> null; 1 -> "1 ad"; else -> "$n ads" }

/** Toast / log text: "Skipped sponsor (45 s)". */
fun skipMessage(s: Segment): String = "Skipped ${s.category} (${Math.round(s.lengthS)} s)"
