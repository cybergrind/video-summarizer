package dev.vsum.listen.logic

/**
 * One `rating` event per slider interaction: every step is offered, nothing is emitted until [settleMs] passed since
 * the last step ([settled]) or the caller flushes ([flush], e.g. the sheet closes). A value equal to the rating the
 * item had when the interaction started is dropped. Switching to another video flushes the previous one at once.
 */
class RatingDebouncer(private val settleMs: Long = 700) {
    data class Pending(val video: String, val value: Int)

    private var pending: Pending? = null
    private var baseline: Int? = null
    private var lastAt = 0L

    /** Returns a [Pending] to emit right now only when a different video's rating was still waiting. */
    fun offer(video: String, value: Int, current: Int?, nowMs: Long): Pending? {
        val flushed = pending?.takeIf { it.video != video }?.let { take() }
        if (pending == null) baseline = current
        pending = Pending(video, value)
        lastAt = nowMs
        return flushed
    }

    /** The pending rating once the slider rested for [settleMs]; null if nothing is due (yet). */
    fun settled(nowMs: Long): Pending? = if (pending != null && nowMs - lastAt >= settleMs) take() else null

    fun flush(): Pending? = take()

    private fun take(): Pending? {
        val p = pending ?: return null
        pending = null
        return p.takeIf { it.value != baseline }
    }
}
