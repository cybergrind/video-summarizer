package dev.vsum.listen.logic

import dev.vsum.listen.data.Item
import dev.vsum.listen.model.Events
import dev.vsum.listen.model.TAGS
import dev.vsum.listen.sync.SyncStore

/**
 * Skip / un-skip an item. Skipping persists the flag and queues one `skip` event (the server retires the item from
 * future manifests; the row stays visible and un-skippable locally until the next sync evicts it) and deletes the
 * local audio so the quota is freed immediately. Un-skipping is local only: the next sync re-downloads the audio.
 */
suspend fun applySkip(store: SyncStore, item: Item, device: String, skipped: Boolean) {
    if (item.skipped == skipped) return
    // skipping releases the storage quota at once (Sync would evict it anyway); un-skip re-downloads on the next sync
    if (skipped) item.audioPath?.let { java.io.File(it).delete() }
    store.upsert(listOf(if (skipped) item.copy(skipped = true, audioPath = null) else item.copy(skipped = false)))
    if (skipped) store.addEvent(Events.skip(item.id, device))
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
