package dev.vsum.listen.model

import androidx.room.ColumnInfo
import androidx.room.Entity
import androidx.room.PrimaryKey
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

/**
 * Upload job for one recorded clip (`POST /api/feedback/audio`). [id] is the client uuid: retries are idempotent, and the
 * server's derived event (`audio_note` for a note, `ask` for an audio ask) carries the same id. [video] is null for an
 * audio ask that is not tied to an item.
 */
@Entity(tableName = "audio_uploads")
data class AudioUpload(
    @PrimaryKey val id: String,
    val video: String?,
    val device: String,
    val ts: String,
    val positionS: Double,
    /** local .m4a under files/voice/; deleted once the server has it. */
    val localPath: String,
    val state: String = UploadState.PENDING,
    val attempts: Int = 0,
    val lastError: String? = null,
    /** server-side path from the 202 reply. */
    val remotePath: String? = null,
    /** [UploadKind.NOTE] (default) or [UploadKind.ASK]; sent as the multipart `kind` field. */
    @ColumnInfo(defaultValue = "note") val kind: String = UploadKind.NOTE,
)

object UploadKind {
    const val NOTE = "note"
    const val ASK = "ask"
    /** Type of the event the server appends once the clip is transcribed. */
    fun remoteType(kind: String) = if (kind == ASK) "ask" else "audio_note"
}

object UploadState {
    const val PENDING = "pending"
    const val UPLOADED = "uploaded"
    /** the server refused the clip for good (413 / 415 / 422); no retry. */
    const val REJECTED = "rejected"
}

@Serializable
data class AudioAck(val id: String, val status: String, val audio_path: String? = null) {
    companion object {
        fun parse(body: String): AudioAck {
            val o = json.parseToJsonElement(body).jsonObject
            return AudioAck(o["id"]!!.jsonPrimitive.content, o["status"]!!.jsonPrimitive.content, o["audio_path"]?.jsonPrimitive?.content)
        }
    }
}
