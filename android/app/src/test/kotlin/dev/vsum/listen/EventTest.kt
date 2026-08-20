package dev.vsum.listen

import dev.vsum.listen.model.Event
import dev.vsum.listen.model.Events
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class EventTest {
    @Test
    fun progressEventSerialisesServerSchema() {
        val e = Events.progress(video = "abc", device = "pixel", posS = 12.5, ts = "2026-08-20T10:00:00Z")
        val obj = Json.parseToJsonElement(Events.encode(listOf(e))).jsonArray[0].jsonObject
        assertEquals("abc", obj["video"]!!.jsonPrimitive.content)
        assertEquals("pixel", obj["device"]!!.jsonPrimitive.content)
        assertEquals("progress", obj["type"]!!.jsonPrimitive.content)
        assertEquals("12.5", obj["pos_s"]!!.jsonPrimitive.content)
        assertEquals("2026-08-20T10:00:00Z", obj["ts"]!!.jsonPrimitive.content)
        assertEquals(36, obj["id"]!!.jsonPrimitive.content.length) // uuid
        assertFalse(obj.containsKey("synced"))
        assertFalse(obj.containsKey("value"))
        assertFalse(obj.containsKey("text"))
    }

    @Test
    fun ratingAndNoteCarryPayload() {
        val r = Events.rating("v", "d", 7)
        val n = Events.note("v", "d", "nice")
        assertEquals(7, r.value)
        assertEquals("rating", r.type)
        assertEquals("nice", n.text)
        assertEquals("note", n.type)
        assertEquals("finished", Events.finished("v", "d").type)
        assertEquals("skip", Events.skip("v", "d").type)
        assertEquals("downloaded", Events.downloaded("v", "d").type)
    }

    @Test
    fun idsAreUnique() {
        assertNotEquals(Events.finished("v", "d").id, Events.finished("v", "d").id)
    }

    @Test
    fun parseAccepted() {
        assertEquals(listOf("a", "b"), Events.parseAccepted("""{"accepted":["a","b"]}"""))
    }

    @Test
    fun eventDefaultsToUnsynced() {
        assertFalse(Events.skip("v", "d").synced)
        assertTrue(Events.skip("v", "d").copy(synced = true).synced)
    }

    @Test
    fun nowIsoIsUtcSeconds() {
        val ts = Events.nowIso()
        assertTrue(ts, Regex("""\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ""").matches(ts))
    }

    @Test
    fun eventIsDataClassWithSchemaFields() {
        val e = Event(id = "i", ts = "t", video = "v", device = "d", type = "skip")
        assertEquals("skip", e.type)
    }
}
