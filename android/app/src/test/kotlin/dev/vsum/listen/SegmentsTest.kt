package dev.vsum.listen

import dev.vsum.listen.data.Item
import dev.vsum.listen.logic.DEFAULT_SKIP_CATEGORIES
import dev.vsum.listen.logic.SkipDecision
import dev.vsum.listen.logic.SkipTracker
import dev.vsum.listen.logic.adCaption
import dev.vsum.listen.logic.adCount
import dev.vsum.listen.logic.skipDecision
import dev.vsum.listen.model.Segment
import dev.vsum.listen.model.parseManifest
import dev.vsum.listen.model.segmentsFrom
import dev.vsum.listen.model.segmentsJson
import dev.vsum.listen.sync.mergeManifest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SegmentsTest {
    private val base = """"id":"x","path":"p","run":"r","title":"t","audio_url":"a","transcript_url":"b","summary_url":"c""""
    private val withSegments = """[{$base,"segments":[
        {"start_s":10.0,"end_s":40.0,"category":"sponsor","source":"sponsorblock","confidence":0.9,"label":null},
        {"start_s":100.5,"end_s":120.0,"category":"interaction","source":"llm","confidence":0.6,"label":"like & subscribe"}]}]"""
    private val sponsor = Segment(10.0, 40.0, "sponsor", "sponsorblock", 0.9)
    private val interaction = Segment(100.5, 120.0, "interaction", "llm", 0.6, "like & subscribe")
    private val intro = Segment(0.0, 5.0, "intro", "llm", 0.5)
    private val segs = listOf(intro, sponsor, interaction)

    @Test
    fun parsesSegments() {
        val s = parseManifest(withSegments)[0].segments
        assertEquals(listOf(sponsor, interaction), s)
        assertNull(s[0].label)
        assertEquals("like & subscribe", s[1].label)
    }

    @Test
    fun absentOrNullSegmentsAreEmpty() {
        assertEquals(emptyList<Segment>(), parseManifest("[{$base}]")[0].segments)
        assertEquals(emptyList<Segment>(), parseManifest("""[{$base,"segments":null}]""")[0].segments)
    }

    @Test
    fun segmentsJsonRoundTripsAndLegacyRowsReadEmpty() {
        assertEquals(segs, segmentsFrom(segmentsJson(segs)))
        assertEquals(emptyList<Segment>(), segmentsFrom("[]"))
        assertEquals(emptyList<Segment>(), segmentsFrom(""))
        assertEquals(emptyList<Segment>(), segmentsFrom("garbage"))
        assertEquals("[]", Item(id = "x", path = "p", run = "r", title = "t", audioUrl = "a", transcriptUrl = "b", summaryUrl = "c").segments)  // v9 column default
    }

    @Test
    fun mergeTakesServerSegmentsAndClearsThemWhenAbsent() {
        val local = mergeManifest(emptyList(), parseManifest(withSegments))
        assertEquals(listOf(sponsor, interaction), segmentsFrom(local[0].segments))
        val again = mergeManifest(local, parseManifest("[{$base}]"))
        assertEquals("[]", again[0].segments)
    }

    @Test
    fun skipInsideEnabledSegment() {
        val d = skipDecision(12.0, segs, DEFAULT_SKIP_CATEGORIES, emptySet())
        assertEquals(SkipDecision.Skip(40.0, sponsor), d)
    }

    @Test
    fun noSkipOutsideSegmentOrAtItsEnd() {
        assertEquals(SkipDecision.None, skipDecision(50.0, segs, DEFAULT_SKIP_CATEGORIES, emptySet()))
        assertEquals(SkipDecision.None, skipDecision(40.0, segs, DEFAULT_SKIP_CATEGORIES, emptySet()))
        assertEquals(SkipDecision.None, skipDecision(12.0, emptyList(), DEFAULT_SKIP_CATEGORIES, emptySet()))
    }

    @Test
    fun disabledCategoryIsNotSkipped() {
        assertEquals(SkipDecision.None, skipDecision(2.0, segs, DEFAULT_SKIP_CATEGORIES, emptySet()))  // intro is off by default
        assertEquals(SkipDecision.Skip(5.0, intro), skipDecision(2.0, segs, setOf("intro"), emptySet()))
        assertEquals(SkipDecision.None, skipDecision(12.0, segs, emptySet(), emptySet()))
    }

    @Test
    fun alreadySkippedSegmentIsLeftAlone() {
        assertEquals(SkipDecision.None, skipDecision(12.0, segs, DEFAULT_SKIP_CATEGORIES, setOf(sponsor)))
        assertEquals(SkipDecision.Skip(120.0, interaction), skipDecision(110.0, segs, DEFAULT_SKIP_CATEGORIES, setOf(sponsor)))
    }

    @Test
    fun trackerSkipsOnceThenHonoursSeekBackAndGrace() {
        val t = SkipTracker()
        assertEquals(SkipDecision.Skip(40.0, sponsor), t.tick(12.0, segs, DEFAULT_SKIP_CATEGORIES, nowMs = 1_000))
        // seek back into the same segment: never re-skipped in this playback
        assertEquals(SkipDecision.None, t.tick(15.0, segs, DEFAULT_SKIP_CATEGORIES, nowMs = 5_000))
        // seek into another segment within 2 s after a skip: honoured
        assertEquals(SkipDecision.Skip(40.0, sponsor), SkipTracker().tick(12.0, segs, DEFAULT_SKIP_CATEGORIES, nowMs = 1_000))
        val t2 = SkipTracker()
        t2.tick(12.0, segs, DEFAULT_SKIP_CATEGORIES, nowMs = 1_000)
        assertEquals(SkipDecision.None, t2.tick(110.0, segs, DEFAULT_SKIP_CATEGORIES, nowMs = 2_500))
        // after the grace the other segment is skipped
        assertEquals(SkipDecision.Skip(120.0, interaction), t2.tick(110.0, segs, DEFAULT_SKIP_CATEGORIES, nowMs = 3_100))
        // new playback item: the set is reset
        t2.reset()
        assertEquals(SkipDecision.Skip(40.0, sponsor), t2.tick(12.0, segs, DEFAULT_SKIP_CATEGORIES, nowMs = 10_000))
    }

    @Test
    fun captionCountsEnabledAdSegments() {
        assertEquals(2, adCount(segs, DEFAULT_SKIP_CATEGORIES))
        assertEquals(3, adCount(segs, setOf("intro", "sponsor", "interaction")))
        assertNull(adCaption(segs, emptySet()))
        assertNull(adCaption(emptyList(), DEFAULT_SKIP_CATEGORIES))
        assertEquals("2 ads", adCaption(segs, DEFAULT_SKIP_CATEGORIES))
        assertEquals("1 ad", adCaption(listOf(sponsor), DEFAULT_SKIP_CATEGORIES))
        assertTrue(DEFAULT_SKIP_CATEGORIES == setOf("sponsor", "selfpromo", "interaction"))
    }
}
