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
    /** the effective rating from any device (server fold), null when never rated or on old servers. */
    val rating: Int? = null,
    /** upload date YYYYMMDD, null if unknown. */
    val published: String? = null,
    /** full publication instant (ISO-8601, UTC) when the server knows it; null on old servers or day-only data. */
    @SerialName("published_at") val publishedAt: String? = null,
    /** when the item entered the server queue (the curator run's start, ISO-8601 UTC); null on old servers. */
    @SerialName("added_at") val addedAt: String? = null,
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
    @SerialName("reason_tags") private val reasonTagsRaw: List<String>? = null,
    @SerialName("assess_tags") private val assessTagsRaw: List<String>? = null,
    @SerialName("overlaps") private val overlapsRaw: List<String>? = null,
    @SerialName("links") private val linksRaw: List<String>? = null,
    /** ad-like spans (sponsor, selfpromo, ...), sorted and non-overlapping; absent / null = none (old servers). */
    @SerialName("segments") private val segmentsRaw: List<Segment>? = null,
) {
    val segments: List<Segment> get() = segmentsRaw.orEmpty()
    /** ranker reason tags (e.g. `ask:rust`, `fresh`); absent / null = none. */
    val reasonTags: List<String> get() = reasonTagsRaw.orEmpty()
    /** curator assessment tags (e.g. `overlap`, `second-hand`). */
    val assessTags: List<String> get() = assessTagsRaw.orEmpty()
    /** vault wikilinks of consumed videos this one overlaps with (`[[videos/<id>]]` or `videos/<id>`). */
    val overlaps: List<String> get() = overlapsRaw.orEmpty()
    /** the ranker's vault evidence links (topics / asks / videos). */
    val links: List<String> get() = linksRaw.orEmpty()
}

val json = Json { ignoreUnknownKeys = true; explicitNulls = false; encodeDefaults = false }

fun parseManifest(text: String): List<ManifestItem> = json.decodeFromString(text)
