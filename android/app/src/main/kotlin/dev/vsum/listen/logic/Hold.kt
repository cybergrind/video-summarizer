package dev.vsum.listen.logic

/** Press interactions of the hold-to-record button (Compose PressInteraction.Press / Release / Cancel). */
enum class HoldEvent { PRESS, RELEASE, CANCEL }

enum class HoldAction { START, STOP, NONE }

/**
 * Hold-to-record gesture: the first press starts a recording, its release or cancellation stops it; anything else is
 * ignored (one recording at a time, no stop without a start). A cancel — the bottom sheet stealing the pointer for a
 * drag — stops like a release, the clip is then judged by [clipOutcome].
 */
class HoldGesture {
    var held = false
        private set

    fun on(event: HoldEvent): HoldAction = when {
        event == HoldEvent.PRESS && !held -> { held = true; HoldAction.START }
        event != HoldEvent.PRESS && held -> { held = false; HoldAction.STOP }
        else -> HoldAction.NONE
    }
}

/** Why a stopped clip is kept or dropped. */
sealed interface ClipOutcome {
    data object Ok : ClipOutcome
    data class TooShort(val durationMs: Long) : ClipOutcome
    data object Empty : ClipOutcome
    data class Failed(val reason: String) : ClipOutcome
}

/**
 * Classify a stopped recording: shorter than [minMs] → [ClipOutcome.TooShort] (even when stop() threw — MediaRecorder
 * throws when nothing was captured yet), then a stop() error → [ClipOutcome.Failed], an empty file → [ClipOutcome.Empty].
 */
fun clipOutcome(stopError: String?, durationMs: Long, bytes: Long, minMs: Long): ClipOutcome = when {
    durationMs < minMs -> ClipOutcome.TooShort(durationMs)
    stopError != null -> ClipOutcome.Failed(stopError)
    bytes <= 0 -> ClipOutcome.Empty
    else -> ClipOutcome.Ok
}
