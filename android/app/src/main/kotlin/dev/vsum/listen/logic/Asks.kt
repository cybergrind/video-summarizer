package dev.vsum.listen.logic

import dev.vsum.listen.model.AudioUpload
import dev.vsum.listen.model.Event
import dev.vsum.listen.model.UploadKind
import dev.vsum.listen.model.UploadState
import dev.vsum.listen.model.RemoteEvent

enum class AskStatus { OPEN, DONE }

/** [audio] is null for a typed ask; for an audio ask it is the clip's upload/transcription state and [event] is synthesized from the upload. */
data class AskRow(val event: Event, val status: AskStatus, val synced: Boolean, val audio: VoiceNoteStatus? = null)

/**
 * Status of an ask = the latest (by ts, then by arrival order) `ask_done` / `ask_reopen` the server holds for it or
 * this device queued (a local "Reopen"); nothing known → open. Asks are listed newest first.
 */
fun askStatus(askId: String, remote: List<RemoteEvent>, local: List<Event> = emptyList()): AskStatus {
    val statuses = remote.map { Triple(it.ts, it.type, it.ask) } + local.map { Triple(it.ts, it.type, it.ask) }
    val last = statuses.withIndex()
        .filter { it.value.third == askId && (it.value.second == "ask_done" || it.value.second == "ask_reopen") }
        .maxWithOrNull(compareBy<IndexedValue<Triple<String, String, String?>>>({ it.value.first }, { it.index }))
        ?.value ?: return AskStatus.OPEN
    return if (last.second == "ask_done") AskStatus.DONE else AskStatus.OPEN
}

/**
 * Typed asks (local `ask` events) merged with audio asks (uploads of kind `ask`): an audio ask's text is the transcript the
 * server sent back as an `ask` event with the upload's id (null until then), its status comes from `ask_done` / `ask_reopen`
 * by that same id, and it counts as sent once the clip is uploaded.
 */
fun askRows(localEvents: List<Event>, remote: List<RemoteEvent>, uploads: List<AudioUpload> = emptyList()): List<AskRow> {
    val typed = localEvents.filter { it.type == "ask" }.map { AskRow(it, askStatus(it.id, remote, localEvents), it.synced) }
    val spoken = uploads.filter { it.kind == UploadKind.ASK }.map { up ->
        val transcript = remoteAskFor(up, remote)
        val status = voiceNoteStatus(up, transcript)
        val event = Event(up.id, up.ts, up.video, up.device, "ask", text = (status as? VoiceNoteStatus.Transcribed)?.text, synced = up.state == UploadState.UPLOADED)
        // status is keyed by the id the server gave the ask (the upload uuid when it honours `id`, else its own)
        val askId = transcript?.id ?: up.id
        AskRow(event, askStatus(askId, remote, localEvents), up.state == UploadState.UPLOADED, status)
    }
    return (typed + spoken).sortedByDescending { it.event.ts }
}

/**
 * The server's `ask` event for an audio ask: by id (the contract: id = client uuid), falling back to the same device + ts —
 * the server at `video.lan` currently mints its own id for transcribed asks but keeps the client's `ts`.
 */
fun remoteAskFor(up: AudioUpload, remote: List<RemoteEvent>): RemoteEvent? =
    remote.firstOrNull { it.id == up.id && it.type == "ask" }
        ?: remote.firstOrNull { it.type == "ask" && it.device == up.device && it.ts == up.ts }

/** True when some ask from this device (typed or spoken) is not known to be done: the sync must read `/api/feedback/events` back. */
fun hasOpenAsk(localEvents: List<Event>, remote: List<RemoteEvent>, uploads: List<AudioUpload> = emptyList()): Boolean =
    askRows(localEvents, remote, uploads).any { it.status == AskStatus.OPEN }
