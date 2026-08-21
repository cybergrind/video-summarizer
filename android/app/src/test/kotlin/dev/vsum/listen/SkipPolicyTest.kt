package dev.vsum.listen

import dev.vsum.listen.logic.DEFAULT_SKIP_CATEGORIES
import dev.vsum.listen.logic.SkipDecision
import dev.vsum.listen.logic.skipDecision
import dev.vsum.listen.model.Segment
import org.junit.Assert.assertEquals
import org.junit.Test

/** The pure auto-skip rule on the real n32mhb2aUsE data: an opt-in outro far ahead never fires; a user mark does. */
class SkipPolicyTest {
    private val outro = Segment(707.106, 727.0, "outro", "sponsorblock")

    @Test
    fun outroAheadOfPositionIsNotSkipped() {
        assertEquals(SkipDecision.None, skipDecision(559.003, listOf(outro), DEFAULT_SKIP_CATEGORIES, emptySet()))
    }

    @Test
    fun userMarkedSegmentSkipsToItsEnd() {
        val user = Segment(499.0, 559.0, "sponsor", "user", 1.0, "marked on phone")
        val d = skipDecision(520.0, listOf(user, outro), DEFAULT_SKIP_CATEGORIES, emptySet())
        assertEquals(SkipDecision.Skip(559.0, user), d)
        assertEquals(SkipDecision.None, skipDecision(559.0, listOf(user, outro), DEFAULT_SKIP_CATEGORIES, emptySet()))
    }
}
