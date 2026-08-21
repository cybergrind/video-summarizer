package dev.vsum.listen.logic

import dev.vsum.listen.ui.Screen

/**
 * Every playback decision in the app, in one place. The UI never looks at the controller to decide anything: it
 * names an intent on the ViewModel (`open`, `toggleForItem`, `play`, `toggleNowPlaying`) and the ViewModel asks here.
 *
 * Bug that motivated this: the player card rendered and toggled the *now-playing* item instead of the one it was
 * opened with, so while A played (or sat paused / stopped) the owner could not select B at all. Decisions are
 * therefore keyed on the screen's item id vs the player's [PlayerState].
 */

/** What the MediaController reports: the loaded item (null = nothing loaded), whether it plays, where it sits. */
data class PlayerState(val id: String?, val playing: Boolean, val positionS: Double)

sealed interface PlayerAction {
    /** The screen's item is the one playing: pause it. */
    data object Pause : PlayerAction

    /** The screen's item is the one playing: do not touch the player, just show it (never restart, "it rewinds a few seconds"). */
    data object NavigateOnly : PlayerAction

    /** The screen's item is loaded but paused: `play()` without rebuilding the playlist; [seekToS] only when the player sits at 0 and a position is saved. */
    data class Resume(val seekToS: Double? = null) : PlayerAction

    /** A different item (or nothing loaded): build the playlist around the screen's item and start at [positionS]. */
    data class StartAt(val positionS: Double) : PlayerAction
}

/** Positions at or below this are "the start" (same threshold the service uses for resume-after-transition). */
const val START_EPSILON_S = 1.0

/**
 * The card's Play/Pause button for [itemId]: pause if this very item plays, resume it if it is the paused one,
 * otherwise start it from [savedPositionS] (replacing whatever plays).
 */
fun playerAction(itemId: String, state: PlayerState?, savedPositionS: Double): PlayerAction = when {
    state?.id != itemId -> PlayerAction.StartAt(savedPositionS)
    state.playing -> PlayerAction.Pause
    state.positionS <= START_EPSILON_S && savedPositionS > START_EPSILON_S -> PlayerAction.Resume(savedPositionS)
    else -> PlayerAction.Resume()
}

/** A "play this" request (Continue card, now-playing bar title, `--es play`): like [playerAction] but never pauses. */
fun playAction(itemId: String, state: PlayerState?, savedPositionS: Double): PlayerAction =
    playerAction(itemId, state, savedPositionS).let { if (it == PlayerAction.Pause) PlayerAction.NavigateOnly else it }

/** Label of the card button for [itemId]: "Pause" only while this very item plays. */
fun buttonLabel(itemId: String, state: PlayerState?): String = if (state?.id == itemId && state.playing) "Pause" else "Play"

/**
 * The player moved [from] one item [to] another (auto-advance, Next/Prev, notification): a card showing the item
 * that moved on follows it; a card opened on any other item (and every other screen) stays put.
 */
fun followTransition(screen: Screen, from: String?, to: String?): Screen =
    if (screen is Screen.Player && from != null && to != null && screen.id == from && to != from) Screen.Player(to) else screen
