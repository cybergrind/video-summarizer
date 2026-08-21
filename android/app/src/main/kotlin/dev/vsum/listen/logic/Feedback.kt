package dev.vsum.listen.logic

import dev.vsum.listen.data.Item
import dev.vsum.listen.model.Events
import dev.vsum.listen.model.TAGS
import dev.vsum.listen.sync.SyncStore

/**
 * Skip / un-skip an item. Skipping persists the flag, deletes the local audio/transcript/summary (the quota is freed
 * immediately) and queues one `skip` event (the server retires the item from future manifests; the next sync evicts
 * the row). A row the sync pre-marked from a curator verdict (skipped, but no local `skip` event yet) counts as not
 * yet skipped: the user's explicit skip still frees the files and tells the server. Skipping a row that already has
 * a local skip event is a no-op. Un-skipping is local only (no-op on a non-skipped row): the next sync re-downloads.
 */
suspend fun applySkip(store: SyncStore, item: Item, device: String, skipped: Boolean) {
    if (!skipped) {
        if (item.skipped) store.upsert(listOf(item.copy(skipped = false)))
        return
    }
    if (item.skipped && store.retirementEvents().any { it.type == "skip" && it.video == item.id }) return
    listOfNotNull(item.audioPath, item.transcriptPath, item.summaryPath).forEach { java.io.File(it).delete() }
    store.upsert(listOf(item.copy(skipped = true, audioPath = null, transcriptPath = null, summaryPath = null)))
    store.addEvent(Events.skip(item.id, device))
}

/** Verdicts a user can disagree with (the caption shows a "Disagree" action for them). */
val DISPUTABLE_VERDICTS = setOf("skip", "demote")

fun isDisputable(item: Item): Boolean = item.verdict in DISPUTABLE_VERDICTS && !item.disputed

/**
 * "Disagree" on a skip/demote verdict: queue a `dispute` event (the server un-retires the video and logs a
 * counter-example) and make the item playable again locally (un-skip, remember the dispute so the caption changes).
 */
suspend fun applyDispute(store: SyncStore, item: Item, device: String, text: String? = null) {
    val verdict = item.verdict?.takeIf { it.isNotBlank() } ?: return
    store.upsert(listOf(item.copy(skipped = false, disputed = true)))
    store.addEvent(Events.dispute(item.id, device, verdict, text))
}

fun tagsOf(item: Item): Set<String> = item.tags.split(',').filter { it.isNotBlank() }.toSet()

/**
 * Chip toggle. Turning a tag on queues one `tag` event and remembers it on the row; turning it off is local only
 * (the server has no un-tag; the user's latest state is what the chips show).
 */
suspend fun applyTag(store: SyncStore, item: Item, device: String, tag: String, on: Boolean) {
    require(tag in TAGS) { "unknown tag $tag" }
    val tags = tagsOf(item)
    if (on == (tag in tags)) return
    val next = if (on) tags + tag else tags - tag
    store.upsert(listOf(item.copy(tags = TAGS.filter { it in next }.joinToString(","))))
    if (on) store.addEvent(Events.tag(item.id, device, tag))
}
