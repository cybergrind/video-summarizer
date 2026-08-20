package dev.vsum.listen.logic

import dev.vsum.listen.model.AudioAck
import dev.vsum.listen.model.AudioUpload
import dev.vsum.listen.model.RemoteEvent
import dev.vsum.listen.model.UploadKind
import dev.vsum.listen.model.UploadState

/** Outcome of one upload attempt, as seen by the state machine (no OkHttp types here so it is unit-testable). */
sealed interface UploadOutcome {
    data class Accepted(val ack: AudioAck) : UploadOutcome
    /** HTTP status the server answered with; 4xx other than 408/429 means the clip will never be accepted. */
    data class Refused(val code: Int, val message: String) : UploadOutcome
    data class Failed(val message: String) : UploadOutcome
}

fun isPermanent(code: Int): Boolean = code in 400..499 && code != 408 && code != 429

/** Pure transition: pending → uploaded (202 or `known`) · pending → rejected (4xx) · pending → pending+1 attempt (I/O error, 5xx). */
fun afterUpload(upload: AudioUpload, outcome: UploadOutcome): AudioUpload = when (outcome) {
    is UploadOutcome.Accepted -> upload.copy(state = UploadState.UPLOADED, attempts = upload.attempts + 1, lastError = null, remotePath = outcome.ack.audio_path ?: upload.remotePath)
    is UploadOutcome.Refused ->
        if (isPermanent(outcome.code)) upload.copy(state = UploadState.REJECTED, attempts = upload.attempts + 1, lastError = "HTTP ${outcome.code}: ${outcome.message}")
        else upload.copy(attempts = upload.attempts + 1, lastError = "HTTP ${outcome.code}: ${outcome.message}")
    is UploadOutcome.Failed -> upload.copy(attempts = upload.attempts + 1, lastError = outcome.message)
}

/** What the sheet shows under a voice note. */
sealed interface VoiceNoteStatus {
    data object Queued : VoiceNoteStatus
    data class Rejected(val why: String) : VoiceNoteStatus
    data object Transcribing : VoiceNoteStatus
    data class Transcribed(val text: String, val lang: String?) : VoiceNoteStatus
    data class TranscriptionFailed(val why: String) : VoiceNoteStatus
}

/** Derive the display state from the upload row and the event the server wrote for it (`audio_note` / `ask`, same id), if fetched yet. */
fun voiceNoteStatus(upload: AudioUpload, remote: RemoteEvent?): VoiceNoteStatus = when {
    upload.state == UploadState.REJECTED -> VoiceNoteStatus.Rejected(upload.lastError ?: "rejected")
    upload.state == UploadState.PENDING -> VoiceNoteStatus.Queued
    remote == null || remote.type != UploadKind.remoteType(upload.kind) -> VoiceNoteStatus.Transcribing
    !remote.text.isNullOrBlank() -> VoiceNoteStatus.Transcribed(remote.text, remote.lang)
    remote.error != null -> VoiceNoteStatus.TranscriptionFailed(remote.error)
    else -> VoiceNoteStatus.Transcribing   // event appended but the worker wrote nothing (text "" and no error): treat as still running
}

/** Uploads whose transcript we still wait for: worth a `GET /api/feedback/events` on the next sync / sheet open. */
fun awaitingTranscript(uploads: List<AudioUpload>, remote: List<RemoteEvent>): List<AudioUpload> {
    val byId = remote.associateBy { it.id }
    return uploads.filter { up ->
        val r = if (up.kind == UploadKind.ASK) remoteAskFor(up, remote) else byId[up.id]
        voiceNoteStatus(up, r) is VoiceNoteStatus.Transcribing
    }
}
