package dev.vsum.listen.logic

/**
 * What a "play this item" request (queue row, Continue card, `--es play`, Play button) must do, given the player's
 * current state. The point: an item that is already playing is never restarted, it is only navigated to
 * (restarting called setMediaItems + seek to the 5-s-old saved position, so the audio jumped back).
 */
sealed interface PlayDecision {
    /** The requested item is the current media item and it is playing: do not touch the player, just show it. */
    data object NavigateOnly : PlayDecision

    /** The requested item is the current media item but paused: `play()` without rebuilding the playlist; [seekToS] only when the player sits at 0 and a position is saved. */
    data class Resume(val seekToS: Double? = null) : PlayDecision

    /** A different item (or nothing loaded): build the playlist and start at [positionS]. */
    data class StartAt(val positionS: Double) : PlayDecision
}

/** Positions at or below this are "the start" (same threshold the service uses for resume-after-transition). */
const val START_EPSILON_S = 1.0

fun playDecision(
    currentId: String?,
    isPlaying: Boolean,
    currentPositionS: Double,
    requestedId: String,
    savedPositionS: Double,
): PlayDecision = when {
    currentId != requestedId -> PlayDecision.StartAt(savedPositionS)
    isPlaying -> PlayDecision.NavigateOnly
    currentPositionS <= START_EPSILON_S && savedPositionS > START_EPSILON_S -> PlayDecision.Resume(savedPositionS)
    else -> PlayDecision.Resume()
}
