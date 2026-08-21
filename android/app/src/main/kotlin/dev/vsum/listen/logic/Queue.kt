package dev.vsum.listen.logic

import dev.vsum.listen.data.Item

const val FINISHED_RATIO = 0.95

fun isFinished(positionS: Double, duration: Double?): Boolean =
    duration != null && duration > 0 && positionS / duration >= FINISHED_RATIO

/** Default queue order: curator priority ascending (unranked last), then newest run first, then manifest order. */
val QUEUE_COMPARATOR: Comparator<Item> = queueComparator(QueueSort())

/** Queue order for the chosen sort (see [queueComparator]); the default is the priority order the server intends. */
fun queueOrder(items: List<Item>, sort: QueueSort = QueueSort()): List<Item> = items.sortedWith(queueComparator(sort))

/** The queue list: skipped rows are hidden unless the "Skipped (N)" chip is on (header counts use the same rule). */
fun visibleQueue(items: List<Item>, showSkipped: Boolean): List<Item> = if (showSkipped) items else items.filter { !it.skipped }

fun unplayedSeconds(items: List<Item>): Double =
    items.filter { !it.finished && it.duration != null }.sumOf { maxOf(0.0, it.duration!! - it.positionS) }

fun formatUnplayed(seconds: Double): String {
    val total = (seconds / 60).toInt()
    val h = total / 60
    val m = total % 60
    return if (h > 0) "$h h ${m.toString().padStart(2, '0')} min" else "$m min"
}

/**
 * Local audio to evict before downloading (quota first): rows with a file whose id the server retired
 * ([retired], see [retiredIds]), rows the user skipped, and rows that left the manifest. Finished-but-unaccepted
 * and unfinished rows keep their audio.
 */
fun evictionCandidates(items: List<Item>, manifestIds: Set<String>, retired: Set<String>): List<Item> =
    items.filter { it.audioPath != null && (it.id in retired || it.skipped || it.id !in manifestIds) }

const val MIN_CAP_GB = 1

/** Settings value -> at least [MIN_CAP_GB]. */
fun clampCapGb(gb: Int): Int = gb.coerceAtLeast(MIN_CAP_GB)

/** Storage cap in bytes for [clampCapGb] gigabytes. */
fun capBytes(gb: Int): Long = clampCapGb(gb) * dev.vsum.listen.sync.ONE_GB

/** "64k", "1.2M": one decimal below 10 of a unit, none above. */
fun formatCompact(n: Long?): String? {
    if (n == null) return null
    val units = listOf(1_000_000_000L to "B", 1_000_000L to "M", 1_000L to "k")
    for ((size, suffix) in units) {
        if (n >= size) {
            val v = n.toDouble() / size
            return if (v < 10) "%.1f%s".format(v, suffix) else "${v.toInt()}$suffix"
        }
    }
    return n.toString()
}

/** Relative bar width for the views meter: views / max views in the queue, 0 when unknown. */
fun viewsRatio(views: Long?, max: Long?): Float =
    if (views == null || max == null || max <= 0) 0f else (views.toFloat() / max).coerceIn(0f, 1f)

private val MONTHS = listOf("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

/** "20260819" -> "19 Aug"; null for anything that is not YYYYMMDD. */
fun formatPublished(yyyymmdd: String?): String? {
    if (yyyymmdd == null || !Regex("""\d{8}""").matches(yyyymmdd)) return null
    val month = yyyymmdd.substring(4, 6).toInt()
    val day = yyyymmdd.substring(6, 8).toInt()
    if (month !in 1..12 || day !in 1..31) return null
    return "$day ${MONTHS[month - 1]}"
}

fun formatClock(seconds: Double): String {
    val s = seconds.toInt().coerceAtLeast(0)
    val h = s / 3600
    val m = s % 3600 / 60
    val sec = s % 60
    return if (h > 0) "%d:%02d:%02d".format(h, m, sec) else "%d:%02d".format(m, sec)
}

/** An item that can go into the playlist: audio on disk, not skipped. Finished items are included only when explicitly started. */
fun isPlayable(item: Item): Boolean = item.audioPath != null && !item.skipped

data class Playlist(val items: List<Item>, val startIndex: Int, val startPositionS: Double)

/**
 * The playlist for "play [startId] then everything after it": queue order, playable, unfinished (plus the start item
 * itself even if finished so a done item can be replayed). Null when the start item is not playable.
 */
fun playlistFor(items: List<Item>, startId: String, sort: QueueSort = QueueSort()): Playlist? {
    val start = items.firstOrNull { it.id == startId && isPlayable(it) } ?: return null
    val list = queueOrder(items, sort).filter { isPlayable(it) && (!it.finished || it.id == startId) }
    val index = list.indexOfFirst { it.id == startId }
    if (index < 0) return null
    return Playlist(list, index, if (start.finished) 0.0 else start.positionS)
}

/** Upcoming items after the current one, for refreshing a live playlist without touching what is playing. */
fun upcoming(items: List<Item>, currentId: String, sort: QueueSort = QueueSort()): List<Item> {
    val ordered = queueOrder(items, sort).filter { isPlayable(it) && !it.finished }
    val idx = ordered.indexOfFirst { it.id == currentId }
    return if (idx >= 0) ordered.drop(idx + 1) else ordered
}

/**
 * What the Continue / Play all card offers: the last played item if it is still playable and unfinished,
 * otherwise the first playable unfinished item in queue order (null = nothing to play).
 */
fun resumeCandidate(items: List<Item>, lastPlayedId: String?, sort: QueueSort = QueueSort()): Item? {
    val last = lastPlayedId?.let { id -> items.firstOrNull { it.id == id } }
    if (last != null && isPlayable(last) && !last.finished) return last
    return queueOrder(items, sort).firstOrNull { isPlayable(it) && !it.finished }
}

/** Caption under a row: "boost · why" from the curator, else the ranker reason; null when there is nothing to say. */
fun verdictCaption(item: Item): String? {
    val why = item.assessReason?.takeIf { it.isNotBlank() } ?: item.reason?.takeIf { it.isNotBlank() }
    val verdict = item.verdict?.takeIf { it.isNotBlank() }
    return when {
        verdict != null && why != null -> "$verdict · $why"
        verdict != null -> verdict
        else -> why
    }
}
