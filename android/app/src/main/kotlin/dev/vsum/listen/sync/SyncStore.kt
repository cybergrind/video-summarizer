package dev.vsum.listen.sync

import dev.vsum.listen.data.Item
import dev.vsum.listen.model.AudioUpload
import dev.vsum.listen.model.Event
import dev.vsum.listen.model.RemoteEvent

/** What Sync needs from local storage; Room implements it in the app, tests use an in-memory map. */
interface SyncStore {
    suspend fun pendingEvents(): List<Event>
    suspend fun markSynced(ids: Collection<String>)
    /** every local finished / skip / dispute event (synced or not); [dev.vsum.listen.logic.retiredIds] folds them. */
    suspend fun retirementEvents(): List<Event>
    /** every ask / ask_reopen event this device ever queued (for the read-back decision). */
    suspend fun asks(): List<Event>
    suspend fun items(): List<Item>
    suspend fun upsert(items: List<Item>)
    suspend fun delete(ids: Collection<String>)
    suspend fun addEvent(event: Event)
    /** voice notes not yet accepted by the server (state = pending). */
    suspend fun pendingUploads(): List<AudioUpload>
    suspend fun saveUpload(upload: AudioUpload)
    suspend fun uploads(): List<AudioUpload>
    suspend fun remoteEvents(): List<RemoteEvent>
    suspend fun saveRemoteEvents(events: List<RemoteEvent>)
}
