package dev.vsum.listen.logic

import dev.vsum.listen.data.Item
import dev.vsum.listen.model.Events
import dev.vsum.listen.sync.SyncStore

/**
 * Skip / un-skip an item. Skipping persists the flag and queues one `skip` event (the server retires the item from
 * future manifests; the row stays visible and un-skippable locally until the next sync prunes it). Un-skipping is
 * local only: there is no server-side un-skip, the next accepted sync removes the row anyway.
 */
suspend fun applySkip(store: SyncStore, item: Item, device: String, skipped: Boolean) {
    if (item.skipped == skipped) return
    store.upsert(listOf(item.copy(skipped = skipped)))
    if (skipped) store.addEvent(Events.skip(item.id, device))
}
