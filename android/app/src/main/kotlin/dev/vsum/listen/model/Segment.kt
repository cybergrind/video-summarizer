package dev.vsum.listen.model

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.builtins.ListSerializer

/** One ad-like span of a video from the manifest (`segments`, sorted, non-overlapping). */
@Serializable
data class Segment(
    @SerialName("start_s") val startS: Double,
    @SerialName("end_s") val endS: Double,
    /** sponsor | selfpromo | interaction | intro | outro | preview | filler */
    val category: String,
    /** sponsorblock | llm | user (an `ad_mark` from the phone); free text, never validated here */
    val source: String = "llm",
    val confidence: Double = 1.0,
    val label: String? = null,
) {
    val lengthS: Double get() = endS - startS
}

val SEGMENT_CATEGORIES = listOf("sponsor", "selfpromo", "interaction", "intro", "outro", "preview", "filler")

private val segmentList = ListSerializer(Segment.serializer())

/** Room stores an item's segments as one JSON text column (v9). */
fun segmentsJson(segments: List<Segment>): String = json.encodeToString(segmentList, segments)

/** Inverse of [segmentsJson]; legacy / blank / broken text reads as no segments. */
fun segmentsFrom(text: String): List<Segment> =
    if (text.isBlank()) emptyList() else runCatching { json.decodeFromString(segmentList, text) }.getOrDefault(emptyList())
