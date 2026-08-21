package dev.vsum.listen

import dev.vsum.listen.logic.capBytes
import dev.vsum.listen.logic.clampCapGb
import dev.vsum.listen.sync.ONE_GB
import org.junit.Assert.assertEquals
import org.junit.Test

class SettingsCapTest {
    @Test
    fun gbToBytes() {
        assertEquals(5 * ONE_GB, capBytes(5))
        assertEquals(ONE_GB, capBytes(1))
    }

    @Test
    fun clampsBelowOneGb() {
        assertEquals(ONE_GB, capBytes(0))
        assertEquals(ONE_GB, capBytes(-3))
        assertEquals(1, clampCapGb(0))
        assertEquals(1, clampCapGb(-9))
        assertEquals(64, clampCapGb(64))
    }
}
