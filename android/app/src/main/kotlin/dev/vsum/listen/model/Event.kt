package dev.vsum.listen.model

import androidx.room.Entity
import androidx.room.PrimaryKey
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.Transient
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import java.time.Instant
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.util.UUID

/** Feedback event: the outbox row and, minus `synced`, exactly the JSON the server accepts. */
@Entity(tableName = "events")
@Serializable
data class Event(
    @PrimaryKey val id: String,
    val ts: String,
    val video: String,
    val device: String,
    val type: String,
    @SerialName("pos_s") val posS: Double? = null,
    val value: Int? = null,
    val text: String? = null,
    @Transient val synced: Boolean = false,
)

object Events {
    private val fmt = DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss'Z'").withZone(ZoneOffset.UTC)

    fun nowIso(): String = fmt.format(Instant.now())

    private fun make(video: String, device: String, type: String, ts: String, posS: Double? = null, value: Int? = null, text: String? = null) =
        Event(UUID.randomUUID().toString(), ts, video, device, type, posS, value, text)

    fun downloaded(video: String, device: String, ts: String = nowIso()) = make(video, device, "downloaded", ts)
    fun progress(video: String, device: String, posS: Double, ts: String = nowIso()) = make(video, device, "progress", ts, posS = posS)
    fun finished(video: String, device: String, ts: String = nowIso()) = make(video, device, "finished", ts)
    fun skip(video: String, device: String, ts: String = nowIso()) = make(video, device, "skip", ts)
    fun rating(video: String, device: String, value: Int, ts: String = nowIso()) = make(video, device, "rating", ts, value = value)
    fun note(video: String, device: String, text: String, ts: String = nowIso()) = make(video, device, "note", ts, text = text)

    fun encode(events: List<Event>): String = json.encodeToString(ListSerializer(Event.serializer()), events)

    fun parseAccepted(body: String): List<String> =
        json.parseToJsonElement(body).jsonObject["accepted"]!!.jsonArray.map { it.jsonPrimitive.content }
}
