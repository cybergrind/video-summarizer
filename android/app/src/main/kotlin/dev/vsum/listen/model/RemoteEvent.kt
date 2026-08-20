package dev.vsum.listen.model

import androidx.room.Entity
import androidx.room.PrimaryKey
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.builtins.ListSerializer

/**
 * Events read back from `GET /api/feedback/events` that the app displays: `audio_note` (transcripts of our voice
 * notes, matched to [AudioUpload] by id), `ask_done` / `ask_reopen` (status of our asks) and `dispute` (other devices
 * un-retiring a video, see [dev.vsum.listen.logic.retiredIds]). Other types are dropped.
 */
@Entity(tableName = "remote_events")
@Serializable
data class RemoteEvent(
    @PrimaryKey val id: String,
    val ts: String,
    val type: String,
    val video: String? = null,
    val device: String? = null,
    val text: String? = null,
    @SerialName("position_s") val positionS: Double? = null,
    val lang: String? = null,
    val error: String? = null,
    /** ask_done / ask_reopen: id of the ask event. */
    val ask: String? = null,
)

/** `ask` is kept for audio asks: the server's transcript arrives as an `ask` event whose id is the upload's uuid. */
val REMOTE_TYPES = setOf("audio_note", "ask", "ask_done", "ask_reopen", "dispute")

fun parseRemoteEvents(body: String): List<RemoteEvent> =
    json.decodeFromString(ListSerializer(RemoteEvent.serializer()), body).filter { it.type in REMOTE_TYPES }
