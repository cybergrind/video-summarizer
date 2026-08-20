package dev.vsum.listen.player

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.media.MediaRecorder
import android.os.Build
import android.util.Log
import dev.vsum.listen.logic.ClipOutcome
import dev.vsum.listen.logic.clipOutcome
import java.io.File
import java.util.UUID

/** What a hold produced: a clip file to queue, or why there is none (shown to the user, never swallowed). */
sealed interface RecordResult {
    data class Clip(val file: File) : RecordResult
    data class Dropped(val why: String) : RecordResult
}

/**
 * Hold-to-record voice notes: AAC in an MPEG-4 container (.m4a, what `POST /api/feedback/audio` expects), written to
 * files/voice/<uuid>.m4a. The caller must hold RECORD_AUDIO (see FeedbackSheet). One recording at a time. Every state
 * transition is logged under [TAG].
 */
class VoiceRecorder(private val context: Context) {
    private var recorder: MediaRecorder? = null
    private var current: File? = null
    private var startedAt = 0L
    private val audioManager get() = context.getSystemService(Context.AUDIO_SERVICE) as AudioManager
    /** Transient exclusive focus for the hold: other apps duck/pause while the mic is open; abandoned in [stop]. */
    private var focus: AudioFocusRequest? = null

    val isRecording get() = recorder != null

    /** Start recording; null = started, else the reason it did not. */
    fun start(): String? {
        if (recorder != null) { Log.i(TAG, "start: already recording ${current?.name}"); return null }
        val dir = File(context.filesDir, "voice").apply { mkdirs() }
        val file = File(dir, "${UUID.randomUUID()}.m4a")
        Log.i(TAG, "start -> ${file.path}")
        @Suppress("DEPRECATION")
        val r = if (Build.VERSION.SDK_INT >= 31) MediaRecorder(context) else MediaRecorder()
        return try {
            r.setAudioSource(MediaRecorder.AudioSource.MIC)
            r.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
            r.setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
            r.setAudioSamplingRate(16_000)
            r.setAudioEncodingBitRate(32_000)
            r.setAudioChannels(1)
            r.setOutputFile(file.path)
            r.setOnErrorListener { _, what, extra -> Log.w(TAG, "recorder error what=$what extra=$extra") }
            r.prepare()
            Log.i(TAG, "prepared")
            requestFocus()
            r.start()
            recorder = r
            current = file
            startedAt = System.currentTimeMillis()
            Log.i(TAG, "recording")
            null
        } catch (e: Exception) {
            Log.w(TAG, "start failed", e)
            abandonFocus()
            r.release()
            file.delete()
            "${e.javaClass.simpleName}: ${e.message}"
        }
    }

    /** Stop and classify the clip (see [dev.vsum.listen.logic.clipOutcome]); a dropped clip's file is deleted. */
    fun stop(): RecordResult {
        val r = recorder ?: return RecordResult.Dropped("not recording").also { Log.i(TAG, "stop: not recording") }
        val file = current
        recorder = null
        current = null
        val stopError = try {
            r.stop(); null
        } catch (e: Exception) {
            Log.w(TAG, "stop failed", e); "${e.javaClass.simpleName}: ${e.message}"
        } finally {
            r.release()
            abandonFocus()
        }
        val durationMs = System.currentTimeMillis() - startedAt
        val bytes = file?.length() ?: 0
        val outcome = clipOutcome(stopError, durationMs, bytes, MIN_MS)
        Log.i(TAG, "stopped after ${durationMs}ms, $bytes bytes -> $outcome")
        if (outcome is ClipOutcome.Ok && file != null) return RecordResult.Clip(file)
        file?.delete()
        return RecordResult.Dropped(
            when (outcome) {
                is ClipOutcome.TooShort -> "too short (${outcome.durationMs} ms): hold the button while speaking"
                is ClipOutcome.Empty -> "nothing was captured"
                is ClipOutcome.Failed -> outcome.reason
                ClipOutcome.Ok -> "no file"
            }
        )
    }

    private fun requestFocus() {
        val req = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE)
            .setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
            .build()
        val granted = audioManager.requestAudioFocus(req) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED
        focus = if (granted) req else null
        Log.i(TAG, "audio focus ${if (granted) "granted" else "denied"}")
    }

    private fun abandonFocus() {
        focus?.let { audioManager.abandonAudioFocusRequest(it); Log.i(TAG, "audio focus abandoned") }
        focus = null
    }

    companion object {
        const val TAG = "vsum.Voice"
        const val MIN_MS = 500L
    }
}
