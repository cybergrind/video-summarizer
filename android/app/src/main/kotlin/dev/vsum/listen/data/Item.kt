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
    /** full ISO-8601 publication instant (v10); preferred over [published] for the age label and the AGE sort. */
    val publishedAt: String? = null,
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
    /** tags the user switched on (comma separated, subset of [dev.vsum.listen.model.TAGS]); each switch-on queued a `tag` event. */
    val tags: String = "",
    /** the user disagreed with the verdict (dispute event queued); the caption shows it and the row is playable again. */
    val disputed: Boolean = false,
    /** JSON arrays of strings (see [dev.vsum.listen.logic.listFrom]); v6 explainability from the manifest. */
    val reasonTags: String = "[]",
    val assessTags: String = "[]",
    val overlaps: String = "[]",
    val links: String = "[]",
    /** JSON array of [dev.vsum.listen.model.Segment] (v9): ad spans the player auto-skips; replaced on every sync. */
    val segments: String = "[]",
    /** ISO-8601 instant of the first sync that delivered this id (v11); "" for rows that predate it (sorted last by ADDED). */
    val addedAt: String = "",
)
