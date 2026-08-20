package dev.vsum.listen.logic

import dev.vsum.listen.model.Event
import dev.vsum.listen.model.RemoteEvent

private val RETIREMENT_TYPES = setOf("finished", "skip", "dispute")

private data class Fold(val ts: String, val type: String, val accepted: Boolean)

/**
 * The one retirement fold (review finding 1): per video, order `finished | skip | dispute` events by `ts` (then by
 * arrival) and let the latest win. A video is retired — and may be pruned — only when that latest event is a
 * finished/skip the server accepted. A later dispute, local or from another device ([remote]), un-retires it; a later
 * skip retires it again. An unaccepted finished/skip never retires (prune waits for the server).
 */
fun retiredIds(local: List<Event>, remote: List<RemoteEvent> = emptyList()): Set<String> {
    val folds = local.filter { it.type in RETIREMENT_TYPES && it.video != null }.map { it.video!! to Fold(it.ts, it.type, it.synced) } +
        remote.filter { it.type == "dispute" && it.video != null }.map { it.video!! to Fold(it.ts, it.type, true) }
    return folds.withIndex()
        .groupBy { it.value.first }
        .mapNotNull { (video, evs) ->
            val last = evs.maxWith(compareBy<IndexedValue<Pair<String, Fold>>>({ it.value.second.ts }, { it.index })).value.second
            video.takeIf { last.type != "dispute" && last.accepted }
        }
        .toSet()
}
