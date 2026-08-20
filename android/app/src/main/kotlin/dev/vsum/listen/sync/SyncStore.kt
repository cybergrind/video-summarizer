package dev.vsum.listen.sync

import dev.vsum.listen.data.Item
import dev.vsum.listen.model.Event

/** What Sync needs from local storage; Room implements it in the app, tests use an in-memory map. */
interface SyncStore {
    suspend fun pendingEvents(): List<Event>
    suspend fun markSynced(ids: Collection<String>)
    /** video ids with a finished/skip event the server has accepted (synced = true). */
    suspend fun acceptedRetired(): Set<String>
    suspend fun items(): List<Item>
    suspend fun upsert(items: List<Item>)
    suspend fun delete(ids: Collection<String>)
    suspend fun addEvent(event: Event)
}
