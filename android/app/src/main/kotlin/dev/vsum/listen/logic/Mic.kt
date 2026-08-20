package dev.vsum.listen.logic

/** What the hold-to-record button is in: permission missing (ask / ask again / blocked for good) or ready to record. */
enum class MicState { ASK, ASK_AGAIN, BLOCKED, READY }

enum class MicAction { REQUEST_PERMISSION, OPEN_SETTINGS, START_RECORDING }

/**
 * [granted] = checkSelfPermission; [deniedOnce] = we asked and the system answered "denied" at least once in this
 * process; [canAskAgain] = shouldShowRequestPermissionRationale (false both before the first ask and after "don't ask
 * again", which is why [deniedOnce] is needed to tell BLOCKED from ASK).
 */
fun micState(granted: Boolean, deniedOnce: Boolean, canAskAgain: Boolean): MicState = when {
    granted -> MicState.READY
    !deniedOnce -> MicState.ASK
    canAskAgain -> MicState.ASK_AGAIN
    else -> MicState.BLOCKED
}

fun onMicPress(state: MicState): MicAction = when (state) {
    MicState.ASK, MicState.ASK_AGAIN -> MicAction.REQUEST_PERMISSION
    MicState.BLOCKED -> MicAction.OPEN_SETTINGS
    MicState.READY -> MicAction.START_RECORDING
}

fun micLabel(state: MicState, recording: Boolean, label: String = "note"): String = when {
    recording -> "● recording…"
    state == MicState.READY -> if (label == "note") "🎤 hold to record" else "🎤 hold to $label"
    state == MicState.BLOCKED -> "🎤 mic blocked · open settings"
    else -> "🎤 allow mic"
}
