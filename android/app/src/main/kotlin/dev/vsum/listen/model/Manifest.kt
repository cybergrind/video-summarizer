package dev.vsum.listen.model

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json

/** One row of GET /api/manifest (server schema, see video_summarizer/webapp.py). */
@Serializable
data class ManifestItem(
    val id: String,
    val path: String,
    val run: String,
    val topic: String? = null,
    val title: String,
    val channel: String? = null,
    val duration: Double? = null,
    val bytes: Long = 0,
    @SerialName("audio_url") val audioUrl: String,
    @SerialName("transcript_url") val transcriptUrl: String,
    @SerialName("summary_url") val summaryUrl: String,
    @SerialName("position_s") val positionS: Double = 0.0,
    val notes: List<String> = emptyList(),
    /** YouTube view count, null if unknown. */
    val views: Long? = null,
    /** upload date YYYYMMDD, null if unknown. */
    val published: String? = null,
    /** effective curator priority, lower = more important; null when the curator has not ranked the item. */
    val priority: Int? = null,
    /** false while the server has only transcribed/assessed the item; summary_url/transcript_url may 404 then. Absent = true (old servers). */
    val summarized: Boolean = true,
    /** curator verdict: keep | boost | demote | skip, or null. */
    val verdict: String? = null,
    @SerialName("ranker_priority") val rankerPriority: Int? = null,
    /** ranker reason (one line). */
    val reason: String? = null,
    @SerialName("assess_reason") val assessReason: String? = null,
)

val json = Json { ignoreUnknownKeys = true; explicitNulls = false; encodeDefaults = false }

fun parseManifest(text: String): List<ManifestItem> = json.decodeFromString(text)
