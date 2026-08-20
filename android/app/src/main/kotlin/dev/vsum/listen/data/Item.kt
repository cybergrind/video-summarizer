package dev.vsum.listen.data

import androidx.room.Entity
import androidx.room.PrimaryKey

/** A queue row: manifest fields + local files + playback state. The UI reads only this table. */
@Entity(tableName = "items")
data class Item(
    @PrimaryKey val id: String,
    val path: String,
    val run: String,
    val topic: String? = null,
    val title: String,
    val channel: String? = null,
    val duration: Double? = null,
    val bytes: Long = 0,
    val audioUrl: String,
    val transcriptUrl: String,
    val summaryUrl: String,
    val audioPath: String? = null,
    val transcriptPath: String? = null,
    val summaryPath: String? = null,
    val positionS: Double = 0.0,
    /** true when positionS changed since the last progress event was queued. */
    val positionDirty: Boolean = false,
    val finished: Boolean = false,
    val rating: Int? = null,
    /** server-side note texts, newline separated. */
    val notes: String = "",
    /** manifest order (run date desc, then server order). */
    val sortKey: Int = 0,
    val views: Long? = null,
    val published: String? = null,
    /** curator priority (lower first), null = unranked (sorted last). */
    val priority: Int? = null,
    /** excluded from the playlist; set by the user (skip event queued) or pre-set by verdict == "skip". */
    val skipped: Boolean = false,
    /** false = server has no summary yet (summary view disabled, text files fetched opportunistically). */
    val summarized: Boolean = true,
    val verdict: String? = null,
    val rankerPriority: Int? = null,
    val reason: String? = null,
    val assessReason: String? = null,
)
