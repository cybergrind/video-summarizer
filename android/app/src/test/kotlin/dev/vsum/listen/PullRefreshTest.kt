package dev.vsum.listen

import dev.vsum.listen.logic.PullRefresh
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Pull-to-refresh is the Sync button: same action, never doubled, indicator = sync state. */
class PullRefreshTest {
    @Test
    fun pullStartsTheSameSyncOnce() {
        var syncing = false
        var syncs = 0
        val pr = PullRefresh({ syncing }) { syncs++; syncing = true }
        assertFalse(pr.refreshing)
        assertTrue(pr.onPull())
        assertEquals(1, syncs)
        assertTrue("indicator follows the sync state", pr.refreshing)
        // a second pull while the sync runs is ignored (the Sync button is disabled in the same situation)
        assertFalse(pr.onPull())
        assertEquals(1, syncs)
        syncing = false
        assertFalse(pr.refreshing)
        assertTrue(pr.onPull())
        assertEquals(2, syncs)
    }
}
