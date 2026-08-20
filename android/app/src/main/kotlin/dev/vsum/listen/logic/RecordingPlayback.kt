package dev.vsum.listen.logic

/**
 * Playback around a voice-note recording: the mic must not hear the episode, so playback is paused when the hold
 * starts and resumed when it ends — but only if it was playing at the start, and only if the user did not take over
 * playback in between (pressed play from the notification, or play then pause again): their last choice stands.
 *
 * [onPlayWhenReadyChanged] is fed from the player's listener. The first `false` after a pause we asked for is our own
 * pause landing; any change after that (or a `true` at any time) is the user's. Changes outside a recording are ignored.
 */
class RecordingPlaybackPolicy {
    private var recording = false
    private var resumeAfter = false
    private var awaitingOwnPause = false

    /** The hold started; returns true when the caller must pause the player. */
    fun onRecordStart(isPlaying: Boolean): Boolean {
        recording = true
        resumeAfter = isPlaying
        awaitingOwnPause = isPlaying
        return isPlaying
    }

    fun onPlayWhenReadyChanged(playWhenReady: Boolean) {
        if (!recording) return
        if (awaitingOwnPause && !playWhenReady) { awaitingOwnPause = false; return }
        resumeAfter = false   // the user took over
    }

    /** The hold ended (stop, cancel, or a failed start); returns true when the caller must resume playback. */
    fun onRecordEnd(): Boolean {
        val resume = recording && resumeAfter
        recording = false
        resumeAfter = false
        awaitingOwnPause = false
        return resume
    }
}
