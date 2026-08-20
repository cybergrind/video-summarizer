package dev.vsum.listen

import dev.vsum.listen.model.parseManifest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class ManifestParseTest {
    private val json = """
        [{"id":"abc123","path":"agents/2026-08-20-d529/abc123-slug","run":"2026-08-20-d529","topic":null,
          "title":"Hello","channel":"DW","duration":61.2,"bytes":5,
          "audio_url":"/out/agents/2026-08-20-d529/abc123-slug/audio.mp3",
          "transcript_url":"/out/agents/2026-08-20-d529/abc123-slug/transcript.json",
          "summary_url":"/out/agents/2026-08-20-d529/abc123-slug/summary.html",
          "position_s":42.5,"notes":["good"],"views":64321,"published":"20260819","priority":2},
         {"id":"def","path":"agents/r/def","run":"r","topic":"ai","title":"Two","channel":null,"duration":null,"bytes":0,
          "audio_url":"/out/agents/r/def/audio.mp3","transcript_url":"/out/agents/r/def/transcript.json",
          "summary_url":"/out/agents/r/def/summary.html","position_s":0,"notes":[]}]
    """.trimIndent()

    @Test
    fun parsesItems() {
        val items = parseManifest(json)
        assertEquals(2, items.size)
        val first = items[0]
        assertEquals("abc123", first.id)
        assertEquals("2026-08-20-d529", first.run)
        assertEquals("DW", first.channel)
        assertEquals(61.2, first.duration!!, 1e-9)
        assertEquals(5L, first.bytes)
        assertEquals("/out/agents/2026-08-20-d529/abc123-slug/audio.mp3", first.audioUrl)
        assertEquals(42.5, first.positionS, 1e-9)
        assertEquals(listOf("good"), first.notes)
        assertNull(items[1].channel)
        assertNull(items[1].duration)
        assertEquals("ai", items[1].topic)
        assertEquals(64321L, first.views)
        assertEquals("20260819", first.published)
        assertNull(items[1].views)       // absent -> null
        assertNull(items[1].published)
        assertEquals(2, first.priority)
        assertNull(items[1].priority)    // absent -> null
    }

    @Test
    fun nullViewsPublishedAndPriorityAreTolerated() {
        val items = parseManifest("""[{"id":"x","path":"p","run":"r","title":"t","audio_url":"a","transcript_url":"b","summary_url":"c","views":null,"published":null,"priority":null}]""")
        assertNull(items[0].views)
        assertNull(items[0].published)
        assertNull(items[0].priority)
    }

    @Test
    fun newCuratorFieldsParse() {
        val items = parseManifest("""[{"id":"x","path":"p","run":"r","title":"t","audio_url":"a","transcript_url":"b","summary_url":"c",
            "summarized":false,"verdict":"boost","priority":3,"ranker_priority":7,"reason":"ranker why","assess_reason":"curator why"}]""")
        val x = items[0]
        assertEquals(false, x.summarized)
        assertEquals("boost", x.verdict)
        assertEquals(3, x.priority)
        assertEquals(7, x.rankerPriority)
        assertEquals("ranker why", x.reason)
        assertEquals("curator why", x.assessReason)
    }

    @Test
    fun newFieldsAbsentOrNullDefaultToOldBehaviour() {
        val absent = parseManifest(json)[0]
        assertEquals(true, absent.summarized)
        assertNull(absent.verdict)
        assertNull(absent.rankerPriority)
        assertNull(absent.reason)
        assertNull(absent.assessReason)
        val nulls = parseManifest("""[{"id":"x","path":"p","run":"r","title":"t","audio_url":"a","transcript_url":"b","summary_url":"c",
            "verdict":null,"ranker_priority":null,"reason":null,"assess_reason":null}]""")[0]
        assertEquals(true, nulls.summarized)
        assertNull(nulls.verdict)
        assertNull(nulls.rankerPriority)
    }

    @Test
    fun emptyList() {
        assertEquals(emptyList<Any>(), parseManifest("[]"))
    }

    @Test
    fun ignoresUnknownKeys() {
        assertEquals(1, parseManifest("""[{"id":"x","path":"p","run":"r","title":"t","audio_url":"a","transcript_url":"b","summary_url":"c","extra":1}]""").size)
    }

    @Test
    fun explainabilityListsParseAndDefaultToEmpty() {
        val x = parseManifest("""[{"id":"x","path":"p","run":"r","title":"t","audio_url":"a","transcript_url":"b","summary_url":"c",
            "reason_tags":["ask:rust","fresh"],"assess_tags":["overlap","second-hand"],"overlaps":["[[videos/abc]]","videos/def"],"links":["topics/rust"]}]""")[0]
        assertEquals(listOf("ask:rust", "fresh"), x.reasonTags)
        assertEquals(listOf("overlap", "second-hand"), x.assessTags)
        assertEquals(listOf("[[videos/abc]]", "videos/def"), x.overlaps)
        assertEquals(listOf("topics/rust"), x.links)
        val absent = parseManifest(json)[0]
        assertEquals(emptyList<String>(), absent.reasonTags)
        assertEquals(emptyList<String>(), absent.assessTags)
        assertEquals(emptyList<String>(), absent.overlaps)
        assertEquals(emptyList<String>(), absent.links)
        val nulls = parseManifest("""[{"id":"x","path":"p","run":"r","title":"t","audio_url":"a","transcript_url":"b","summary_url":"c",
            "reason_tags":null,"assess_tags":null,"overlaps":null,"links":null}]""")[0]
        assertEquals(emptyList<String>(), nulls.reasonTags)
        assertEquals(emptyList<String>(), nulls.links)
    }
}
