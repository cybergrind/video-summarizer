package dev.vsum.listen

import dev.vsum.listen.logic.AskStatus
import dev.vsum.listen.logic.askRows
import dev.vsum.listen.model.AudioUpload
import dev.vsum.listen.model.Events
import dev.vsum.listen.model.UploadState
import dev.vsum.listen.model.UploadKind
import dev.vsum.listen.sync.ServerApi
import dev.vsum.listen.sync.Syncer
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

/** Voice-note upload path end to end against a fake server: multipart shape, idempotent id, retry/reject states, read-back of the transcript. */
class AudioUploadSyncTest {
    @get:Rule val tmp = TemporaryFolder()
    private val server = MockWebServer()
    private val store = InMemoryStore()
    private val audioRequests = mutableListOf<RecordedRequest>()
    private var audioStatus = 202
    private var eventsBody = "[]"
    private var eventsCalls = 0
    private lateinit var files: File

    @Before
    fun setUp() {
        files = tmp.newFolder("files")
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse = when {
                request.path == "/api/feedback/audio" -> {
                    audioRequests += request
                    if (audioStatus == 202) MockResponse().setResponseCode(202).setBody("""{"id":"u1","status":"accepted","audio_path":"feedback/audio/srv.m4a"}""")
                    else MockResponse().setResponseCode(audioStatus).setBody("""{"detail":"no"}""")
                }
                request.path!!.startsWith("/api/feedback/events") && request.method == "GET" -> { eventsCalls++; MockResponse().setBody(eventsBody) }
                request.path == "/api/feedback/events" -> {
                    val ids = Regex(""""id":"([^"]+)"""").findAll(request.body.readUtf8()).map { it.groupValues[1] }
                    MockResponse().setBody("""{"accepted":[${ids.joinToString(",") { "\"$it\"" }}]}""")
                }
                request.path!!.startsWith("/api/manifest") -> MockResponse().setBody("[]")
                else -> MockResponse().setResponseCode(404)
            }
        }
        server.start()
    }

    @After
    fun tearDown() = server.shutdown()

    private fun syncer() = Syncer(ServerApi(OkHttpClient(), server.url("/").toString().trimEnd('/')), store, files, "pixel")

    private fun recording(): File = File(files, "voice/u1.m4a").apply { parentFile!!.mkdirs(); writeBytes(ByteArray(3000) { 7 }) }

    /** name -> (headers, body) for each multipart part; the boundary comes from the Content-Type header. */
    private fun parts(req: RecordedRequest): Map<String, Pair<String, String>> {
        val boundary = Regex("boundary=([^;]+)").find(req.getHeader("Content-Type")!!)!!.groupValues[1]
        return req.body.readUtf8().split("--$boundary").drop(1).filterNot { it.startsWith("--") }.associate { part ->
            val (headers, body) = part.removePrefix("\r\n").split("\r\n\r\n", limit = 2)
            Regex("name=\"([^\"]+)\"").find(headers)!!.groupValues[1] to (headers to body.removeSuffix("\r\n"))
        }
    }

    private fun queued(file: File) = AudioUpload("u1", "vid1", "pixel", "2026-08-20T10:00:00Z", 42.5, file.path)

    @Test
    fun uploadsMultipartWithClientIdAndMarksUploaded() = runBlocking {
        val file = recording()
        store.saveUpload(queued(file))
        val result = syncer().sync()
        assertTrue(result.errors.joinToString(), result.ok)
        assertEquals(1, result.uploaded)
        val req = audioRequests.single()
        assertTrue(req.getHeader("Content-Type")!!.startsWith("multipart/form-data"))
        val form = parts(req)
        assertEquals("vid1", form["video"]!!.second)
        assertEquals("pixel", form["device"]!!.second)
        assertEquals("42.5", form["position_s"]!!.second)
        assertEquals("u1", form["id"]!!.second)
        assertEquals("2026-08-20T10:00:00Z", form["ts"]!!.second)
        assertEquals("note", form["kind"]!!.second)
        assertTrue(form["audio"]!!.first.contains("filename=\"u1.m4a\""))
        assertTrue(form["audio"]!!.first.contains("Content-Type: audio/mp4"))
        assertEquals(3000, form["audio"]!!.second.length)
        val up = store.uploads["u1"]!!
        assertEquals(UploadState.UPLOADED, up.state)
        assertEquals("feedback/audio/srv.m4a", up.remotePath)
        assertFalse("local clip deleted once the server has it", file.exists())
        // nothing pending any more: a second sync does not re-send
        syncer().sync()
        assertEquals(1, audioRequests.size)
    }

    @Test
    fun audioAskUploadsWithKindAskAndNoVideoPart() = runBlocking {
        val file = recording()
        store.saveUpload(AudioUpload("u1", null, "pixel", "2026-08-20T10:00:00Z", 0.0, file.path, kind = UploadKind.ASK))
        val result = syncer().sync()
        assertTrue(result.errors.joinToString(), result.ok)
        val form = parts(audioRequests.single())
        assertEquals("ask", form["kind"]!!.second)
        assertFalse("no video part for an ask that is not tied to an item", form.containsKey("video"))
        assertEquals("u1", form["id"]!!.second)
        assertEquals(UploadState.UPLOADED, store.uploads["u1"]!!.state)
    }

    @Test
    fun audioAskTranscriptIsReadBackAsAnAskEventWithTheUploadId() = runBlocking {
        store.saveUpload(AudioUpload("u1", null, "pixel", "2026-08-20T10:00:00Z", 0.0, recording().path, kind = UploadKind.ASK))
        eventsBody = """[
          {"id":"u1","ts":"t","video":null,"device":"pixel","type":"ask","audio_path":"feedback/audio/srv.m4a","text":"find me rust async talks","lang":"en","received":"t"},
          {"id":"dn","ts":"t2","video":null,"device":"web","type":"ask_done","ask":"u1"}
        ]"""
        val result = syncer().sync()
        assertTrue(result.errors.joinToString(), result.ok)
        assertEquals("find me rust async talks", store.remote["u1"]!!.text)
        val rows = askRows(emptyList(), store.remote.values.toList(), store.uploads.values.toList())
        assertEquals(1, rows.size)
        assertEquals("find me rust async talks", rows[0].event.text)
        assertEquals(AskStatus.DONE, rows[0].status)
    }

    @Test
    fun serverErrorKeepsItPendingAndRetriesNextSyncWithSameId() = runBlocking {
        val file = recording()
        store.saveUpload(queued(file))
        audioStatus = 500
        val r1 = syncer().sync()
        assertFalse(r1.ok)
        assertEquals(UploadState.PENDING, store.uploads["u1"]!!.state)
        assertEquals(1, store.uploads["u1"]!!.attempts)
        assertTrue(file.exists())
        audioStatus = 202
        val r2 = syncer().sync()
        assertTrue(r2.ok)
        assertEquals(UploadState.UPLOADED, store.uploads["u1"]!!.state)
        assertEquals(2, audioRequests.size)
        audioRequests.forEach { assertEquals("u1", parts(it)["id"]!!.second) }
    }

    @Test
    fun tooLargeIsRejectedForGoodAndTheClipIsDropped() = runBlocking {
        val file = recording()
        store.saveUpload(queued(file))
        audioStatus = 413
        syncer().sync()
        assertEquals(UploadState.REJECTED, store.uploads["u1"]!!.state)
        assertFalse(file.exists())
        syncer().sync()
        assertEquals(1, audioRequests.size)
    }

    @Test
    fun missingRecordingIsRejectedWithoutNetwork() = runBlocking {
        store.saveUpload(queued(File(files, "voice/gone.m4a")))
        syncer().sync()
        assertEquals(UploadState.REJECTED, store.uploads["u1"]!!.state)
        assertEquals(0, audioRequests.size)
    }

    @Test
    fun transcriptAndAskStatusAreReadBackAfterUpload() = runBlocking {
        store.saveUpload(queued(recording()))
        val ask = Events.ask("pixel", "more like this?")
        store.addEvent(ask)
        eventsBody = """[
          {"id":"u1","ts":"t","video":"vid1","device":"pixel","type":"audio_note","audio_path":"feedback/audio/srv.m4a","text":"remember the bit about tokio","position_s":42.5,"lang":"en","received":"t"},
          {"id":"x","ts":"t","video":"vid1","device":"pixel","type":"rating","value":8},
          {"id":"dn","ts":"t","video":null,"device":"web","type":"ask_done","ask":"${ask.id}"}
        ]"""
        val result = syncer().sync()
        assertTrue(result.errors.joinToString(), result.ok)
        assertEquals(setOf("u1", "dn"), store.remote.keys)
        assertEquals("remember the bit about tokio", store.remote["u1"]!!.text)
        assertEquals(1, eventsCalls)
    }

    @Test
    fun askOnlyDeviceReadsBackUntilTheAskIsDone() = runBlocking {
        val ask = Events.ask("pixel", "anything on io_uring?")
        store.addEvent(ask)
        // first sync: the ask is flushed and the read-back happens in the same sync, the server has nothing yet
        val r1 = syncer().sync()
        assertTrue(r1.errors.joinToString(), r1.ok)
        assertTrue(store.events[ask.id]!!.synced)
        assertEquals(1, eventsCalls)
        assertEquals(AskStatus.OPEN, askRows(store.events.values.toList(), store.remote.values.toList()).single().status)
        // second sync: still open -> read again, still nothing
        syncer().sync()
        assertEquals(2, eventsCalls)
        // research finished it
        eventsBody = """[{"id":"dn","ts":"2026-08-21T10:00:00Z","video":null,"device":"web","type":"ask_done","ask":"${ask.id}"}]"""
        syncer().sync()
        assertEquals(3, eventsCalls)
        assertEquals(AskStatus.DONE, askRows(store.events.values.toList(), store.remote.values.toList()).single().status)
    }

    @Test
    fun noUploadsNoAsksNoReadBack() = runBlocking {
        syncer().sync()
        assertEquals(0, eventsCalls)
    }
}
