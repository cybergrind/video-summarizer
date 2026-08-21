package dev.vsum.listen

import dev.vsum.listen.logic.applyDispute
import dev.vsum.listen.logic.applyTag
import dev.vsum.listen.logic.isDisputable
import dev.vsum.listen.logic.tagsOf
import dev.vsum.listen.model.Events
import dev.vsum.listen.model.TAGS
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Event building for the W2 feedback types, checked against the server schema (feedback.py validate_event). */
class FeedbackEventsTest {
    private fun encoded(e: dev.vsum.listen.model.Event) = Json.parseToJsonElement(Events.encode(listOf(e))).jsonArray[0].jsonObject

    @Test
    fun adMarkCarriesPositionAsPosS() {
        val o = encoded(Events.adMark("v", "d", 559.0))
        assertEquals("ad_mark", o["type"]!!.jsonPrimitive.content)
        assertEquals("559.0", o["pos_s"]!!.jsonPrimitive.content)
        assertEquals("v", o["video"]!!.jsonPrimitive.content)
        assertFalse(o.containsKey("position_s"))
    }

    @Test
    fun noteCarriesPositionAsPositionS() {
        val o = encoded(Events.note("v", "d", "hi", positionS = 12.5))
        assertEquals("note", o["type"]!!.jsonPrimitive.content)
        assertEquals("12.5", o["position_s"]!!.jsonPrimitive.content)
        assertFalse(o.containsKey("pos_s"))
        assertFalse(encoded(Events.note("v", "d", "hi")).containsKey("position_s"))
        assertEquals(0.0, Events.note("v", "d", "x", positionS = -3.0).positionS!!, 1e-9)  // server rejects < 0
    }

    @Test
    fun homeAskHasNoVideoKeyAndItemAskHasOne() {
        val home = encoded(Events.ask("d", "more on rust async"))
        assertEquals("ask", home["type"]!!.jsonPrimitive.content)
        assertFalse(home.containsKey("video"))
        assertEquals("more on rust async", home["text"]!!.jsonPrimitive.content)
        assertEquals("v", encoded(Events.ask("d", "why?", video = "v"))["video"]!!.jsonPrimitive.content)
    }

    @Test
    fun disputeCarriesVerdictAndOptionalText() {
        val o = encoded(Events.dispute("v", "d", "skip", "it is relevant"))
        assertEquals("dispute", o["type"]!!.jsonPrimitive.content)
        assertEquals("skip", o["verdict"]!!.jsonPrimitive.content)
        assertEquals("it is relevant", o["text"]!!.jsonPrimitive.content)
        assertFalse(encoded(Events.dispute("v", "d", "demote", "  ")).containsKey("text"))
    }

    @Test
    fun tagEventsOnlyForKnownTags() {
        TAGS.forEach { assertEquals(it, encoded(Events.tag("v", "d", it))["tag"]!!.jsonPrimitive.content) }
        assertEquals(listOf("clickbait", "too-basic", "already-knew", "great-author", "more-like-this"), TAGS)
        assertTrue(runCatching { Events.tag("v", "d", "boring") }.isFailure)
    }

    @Test
    fun toggleTagQueuesOneEventPerSwitchOnAndRemembersOnTheRow() = runBlocking {
        val store = InMemoryStore()
        val item = item("v")
        store.upsert(listOf(item))
        applyTag(store, item, "d", "great-author", true)
        applyTag(store, store.items["v"]!!, "d", "great-author", true)   // no-op: already on
        applyTag(store, store.items["v"]!!, "d", "clickbait", true)
        assertEquals(setOf("clickbait", "great-author"), tagsOf(store.items["v"]!!))
        assertEquals(listOf("great-author", "clickbait"), store.events.values.map { it.tag })
        applyTag(store, store.items["v"]!!, "d", "clickbait", false)     // local only
        assertEquals(setOf("great-author"), tagsOf(store.items["v"]!!))
        assertEquals(2, store.events.size)
    }

    @Test
    fun disputeUnskipsLocallyAndQueuesEvent() = runBlocking {
        val store = InMemoryStore()
        val item = item("v").copy(verdict = "skip", skipped = true, assessReason = "old news")
        store.upsert(listOf(item))
        assertTrue(isDisputable(item))
        applyDispute(store, item, "d", "not old for me")
        val row = store.items["v"]!!
        assertFalse(row.skipped)
        assertTrue(row.disputed)
        assertFalse(isDisputable(row))   // one dispute per verdict
        val e = store.events.values.single()
        assertEquals("dispute", e.type)
        assertEquals("skip", e.verdict)
        assertEquals("not old for me", e.text)
        assertFalse(e.synced)
    }

    @Test
    fun onlySkipAndDemoteAreDisputableAndNoVerdictMeansNoEvent() = runBlocking {
        assertTrue(isDisputable(item("v").copy(verdict = "demote")))
        assertFalse(isDisputable(item("v").copy(verdict = "boost")))
        assertFalse(isDisputable(item("v")))
        val store = InMemoryStore()
        applyDispute(store, item("v"), "d")
        assertNull(store.events.values.firstOrNull())
    }
}
