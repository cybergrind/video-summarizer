package dev.vsum.listen.logic

/**
 * Pull-down-to-refresh on the queue / Asks lists is the Sync button by another gesture: it must run the very same
 * action (events up, manifest down) and must never start a second sync while one is in flight. The indicator
 * mirrors the sync state, so a pull during a running sync just shows the existing progress.
 */
class PullRefresh(private val isSyncing: () -> Boolean, private val sync: () -> Unit) {
    /** What the pull indicator shows: true exactly while a sync runs, whoever started it. */
    val refreshing: Boolean get() = isSyncing()

    /** The pull gesture landed: start the sync unless one is already running. Returns whether a sync was started. */
    fun onPull(): Boolean {
        if (isSyncing()) return false
        sync()
        return true
    }
}
