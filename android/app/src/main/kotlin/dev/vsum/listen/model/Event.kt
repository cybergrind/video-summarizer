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

/** The five tags the server accepts for a `tag` event (chips in the feedback sheet). */
val TAGS = listOf("clickbait", "too-basic", "already-knew", "great-author", "more-like-this")

/** Feedback event: the outbox row and, minus `synced`, exactly the JSON the server accepts. `video` is null only for home-screen asks. */
@Entity(tableName = "events")
@Serializable
data class Event(
    @PrimaryKey val id: String,
    val ts: String,
    val video: String?,
    val device: String,
    val type: String,
    @SerialName("pos_s") val posS: Double? = null,
    val value: Int? = null,
    val text: String? = null,
    @SerialName("position_s") val positionS: Double? = null,
    val tag: String? = null,
    val verdict: String? = null,
    /** ask_done / ask_reopen: id of the ask event. */
    val ask: String? = null,
    @Transient val synced: Boolean = false,
)

object Events {
    private val fmt = DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss'Z'").withZone(ZoneOffset.UTC)

    fun nowIso(): String = fmt.format(Instant.now())

    private fun make(
        video: String?, device: String, type: String, ts: String, posS: Double? = null, value: Int? = null, text: String? = null,
        positionS: Double? = null, tag: String? = null, verdict: String? = null, ask: String? = null,
    ) = Event(UUID.randomUUID().toString(), ts, video, device, type, posS, value, text, positionS, tag, verdict, ask)

    fun downloaded(video: String, device: String, ts: String = nowIso()) = make(video, device, "downloaded", ts)
    fun progress(video: String, device: String, posS: Double, ts: String = nowIso()) = make(video, device, "progress", ts, posS = posS)
    fun finished(video: String, device: String, ts: String = nowIso()) = make(video, device, "finished", ts)
    fun skip(video: String, device: String, ts: String = nowIso()) = make(video, device, "skip", ts)
    fun rating(video: String, device: String, value: Int, ts: String = nowIso()) = make(video, device, "rating", ts, value = value)
    /** "Mark ad" on the player: the server turns it into a user segment [posS-60, posS] (feedback.py `ad_mark`). */
    fun adMark(video: String, device: String, posS: Double, ts: String = nowIso()) = make(video, device, "ad_mark", ts, posS = posS.coerceAtLeast(0.0))
    /** [positionS] = playback position when the note was taken from the player; null from the queue. */
    fun note(video: String, device: String, text: String, positionS: Double? = null, ts: String = nowIso()) =
        make(video, device, "note", ts, text = text, positionS = positionS?.coerceAtLeast(0.0))
    /** Home-screen ask has no video; from the item sheet it carries one. */
    fun ask(device: String, text: String, video: String? = null, ts: String = nowIso()) = make(video, device, "ask", ts, text = text)
    /** "Reopen" on a done ask: the server flips the ask back to open (`ask_reopen {ask: <original id>}`). */
    fun askReopen(device: String, askId: String, ts: String = nowIso()) = make(null, device, "ask_reopen", ts, ask = askId)
    fun dispute(video: String, device: String, verdict: String, text: String? = null, ts: String = nowIso()) =
        make(video, device, "dispute", ts, text = text?.takeIf { it.isNotBlank() }, verdict = verdict)
    fun tag(video: String, device: String, tag: String, ts: String = nowIso()): Event {
        require(tag in TAGS) { "unknown tag $tag" }
        return make(video, device, "tag", ts, tag = tag)
    }

    fun encode(events: List<Event>): String = json.encodeToString(ListSerializer(Event.serializer()), events)

    fun parseAccepted(body: String): List<String> =
        json.parseToJsonElement(body).jsonObject["accepted"]!!.jsonArray.map { it.jsonPrimitive.content }
}
