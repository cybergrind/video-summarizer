package dev.vsum.listen

import dev.vsum.listen.logic.RecordingPlaybackPolicy
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Recording a voice note must silence playback: pause when the hold starts (only if something is playing) and resume
 * when it ends — unless the user changed playback themselves in between, in which case their choice stands.
 */
class RecordingPlaybackTest {
    @Test
    fun pausesWhenPlayingAndResumesAfter() {
        val p = RecordingPlaybackPolicy()
        assertTrue(p.onRecordStart(isPlaying = true))
        p.onPlayWhenReadyChanged(false)          // our own pause landing
        assertTrue(p.onRecordEnd())
    }

    @Test
    fun doesNothingWhenNotPlaying() {
        val p = RecordingPlaybackPolicy()
        assertFalse(p.onRecordStart(isPlaying = false))
        assertFalse(p.onRecordEnd())
    }

    @Test
    fun userPressingPlayDuringRecordingIsLeftAlone() {
        val p = RecordingPlaybackPolicy()
        assertTrue(p.onRecordStart(isPlaying = true))
        p.onPlayWhenReadyChanged(false)          // our pause
        p.onPlayWhenReadyChanged(true)           // user hit play from the notification
        assertFalse(p.onRecordEnd())
    }

    @Test
    fun userPausingAgainAfterOurPauseIsRespected() {
        val p = RecordingPlaybackPolicy()
        assertTrue(p.onRecordStart(isPlaying = true))
        p.onPlayWhenReadyChanged(false)          // our pause
        p.onPlayWhenReadyChanged(true)           // user: play
        p.onPlayWhenReadyChanged(false)          // user: pause again
        assertFalse(p.onRecordEnd())
    }

    @Test
    fun endWithoutStartAndDoubleEndResumeNothing() {
        val p = RecordingPlaybackPolicy()
        assertFalse(p.onRecordEnd())
        assertTrue(p.onRecordStart(isPlaying = true))
        p.onPlayWhenReadyChanged(false)
        assertTrue(p.onRecordEnd())
        assertFalse(p.onRecordEnd())             // failure path after a successful stop must not resume twice
    }

    @Test
    fun playbackChangesOutsideARecordingAreIgnored() {
        val p = RecordingPlaybackPolicy()
        p.onPlayWhenReadyChanged(false)
        p.onPlayWhenReadyChanged(true)
        assertTrue(p.onRecordStart(isPlaying = true))
        assertTrue(p.onRecordEnd())              // pause callback may not have arrived yet: still resume
    }
}
