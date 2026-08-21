package dev.vsum.listen.logic

import dev.vsum.listen.data.Item
import java.time.Instant

enum class SortMode { PRIORITY, RATING, AGE }

/** The queue's sort control: a mode plus "reversed". Unranked / unrated / undated rows stay last in both directions. */
data class QueueSort(val mode: SortMode = SortMode.PRIORITY, val reversed: Boolean = false) {
    /** Settings key form, e.g. `rating:desc`. */
    val key: String get() = mode.name.lowercase() + if (reversed) ":rev" else ""

    companion object {
        fun parse(key: String?): QueueSort {
            val parts = key?.split(':') ?: return QueueSort()
            val mode = SortMode.entries.firstOrNull { it.name.equals(parts[0], ignoreCase = true) } ?: return QueueSort()
            return QueueSort(mode, parts.getOrNull(1) == "rev")
        }
    }
}

private fun <T : Comparable<T>> primary(reversed: Boolean): Comparator<T?> =
    nullsLast(if (reversed) reverseOrder() else naturalOrder())

/** Priority: curator priority ascending (unranked last), newest run first, then manifest order. */
private fun priorityComparator(reversed: Boolean): Comparator<Item> =
    compareBy<Item, Int?>(primary(reversed)) { it.priority }
        .let { if (reversed) it.thenBy { i -> i.run }.thenByDescending { i -> i.sortKey } else it.thenByDescending { i -> i.run }.thenBy { i -> i.sortKey } }

fun queueComparator(sort: QueueSort): Comparator<Item> = when (sort.mode) {
    SortMode.PRIORITY -> priorityComparator(sort.reversed)
    // highest rating first (reverse: lowest first), unrated last either way; ties in priority order
    SortMode.RATING -> compareBy<Item, Int?>(primary(!sort.reversed)) { it.rating }.then(priorityComparator(false))
    // newest first (reverse: oldest first) by the full instant when known, else the upload day at 00:00 UTC; unknown last either way
    SortMode.AGE -> compareBy<Item, Instant?>(primary(!sort.reversed)) { publishedInstant(it.published, it.publishedAt) }.then(priorityComparator(false))
}
