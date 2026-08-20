package dev.vsum.listen

import dev.vsum.listen.data.Item
import dev.vsum.listen.model.Event
import dev.vsum.listen.model.Events
import dev.vsum.listen.sync.ServerApi
import dev.vsum.listen.sync.SyncStore
import dev.vsum.listen.sync.Syncer
import dev.vsum.listen.sync.mergeManifest
import dev.vsum.listen.model.parseManifest
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

class InMemoryStore : SyncStore {
    val events = linkedMapOf<String, Event>()
    val items = linkedMapOf<String, Item>()
    override suspend fun pendingEvents() = events.values.filter { !it.synced }
    override suspend fun markSynced(ids: Collection<String>) {
        ids.forEach { id -> events[id]?.let { events[id] = it.copy(synced = true) } }
    }
    override suspend fun acceptedRetired() =
        events.values.filter { it.synced && (it.type == "finished" || it.type == "skip") }.map { it.video }.toSet()
    override suspend fun items() = items.values.toList()
    override suspend fun upsert(items: List<Item>) = items.forEach { this.items[it.id] = it }
    override suspend fun delete(ids: Collection<String>) = ids.forEach { items.remove(it) }
    override suspend fun addEvent(event: Event) { events[event.id] = event }
}

class SyncTest {
    @get:Rule val tmp = TemporaryFolder()
    private val server = MockWebServer()
    private lateinit var store: InMemoryStore
    private lateinit var files: File
    private val audioBytes = "0123456789".toByteArray()
    private val requests = mutableListOf<RecordedRequest>()
    private var failEvents = false
    private var failManifest = false
    private var manifestJson = "[]"
    private val priorities = mutableMapOf<String, Int>()
    private val verdicts = mutableMapOf<String, String>()
    private val unsummarized = mutableSetOf<String>()

    private fun manifest(vararg ids: String) = ids.joinToString(",", "[", "]") { id ->
        val priority = priorities[id]?.toString() ?: "null"
        val extra = (verdicts[id]?.let { ""","verdict":"$it","assess_reason":"because"""" } ?: "") +
            (if (id in unsummarized) ""","summarized":false""" else "")
        """{"id":"$id","path":"agents/r/$id","run":"r","title":"T $id","duration":100,"bytes":10,"priority":$priority$extra,
            "audio_url":"/out/agents/r/$id/audio.mp3","transcript_url":"/out/agents/r/$id/transcript.json",
            "summary_url":"/out/agents/r/$id/summary.html","position_s":0,"notes":[]}"""
    }

    @Before
    fun setUp() {
        files = tmp.newFolder("files")
        store = InMemoryStore()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                requests += request
                val path = request.path ?: ""
                return when {
                    path.startsWith("/api/feedback/events") -> if (failEvents) MockResponse().setResponseCode(500) else {
                        val ids = Regex(""""id":"([^"]+)"""").findAll(request.body.readUtf8()).map { it.groupValues[1] }
                        MockResponse().setBody("""{"accepted":[${ids.joinToString(",") { "\"$it\"" }}]}""")
                    }
                    path.startsWith("/api/manifest") -> if (failManifest) MockResponse().setResponseCode(500) else MockResponse().setBody(manifestJson)
                    path.endsWith("audio.mp3") -> {
                        val range = request.getHeader("Range")
                        if (range != null) {
                            val from = range.removePrefix("bytes=").removeSuffix("-").toInt()
                            MockResponse().setResponseCode(206).setBody(okio.Buffer().write(audioBytes, from, audioBytes.size - from))
                        } else MockResponse().setBody(okio.Buffer().write(audioBytes))
                    }
                    path.endsWith("transcript.json") -> if (path.split("/")[4] in unsummarized) MockResponse().setResponseCode(404)
                        else MockResponse().setBody("""[{"start":0,"end":100,"text":"x"}]""")
                    path.endsWith("summary.html") -> if (path.split("/")[4] in unsummarized) MockResponse().setResponseCode(404)
                        else MockResponse().setBody("<!DOCTYPE html><html></html>")
                    else -> MockResponse().setResponseCode(404)
                }
            }
        }
        server.start()
    }

    @After
    fun tearDown() = server.shutdown()

    private fun syncer() = Syncer(ServerApi(OkHttpClient(), server.url("/").toString().trimEnd('/')), store, files, "pixel")

    @Test
    fun pushesOutboxFirstThenMarksSynced() = runBlocking {
        store.addEvent(Events.finished("v1", "pixel"))
        store.addEvent(Events.rating("v1", "pixel", 8))
        val result = syncer().sync()
        assertTrue(result.errors.toString(), result.ok)
        assertEquals(2, result.pushed)
        assertTrue(store.events.values.all { it.synced })
        assertEquals("/api/feedback/events", requests[0].path)
        assertEquals("POST", requests[0].method)
        assertEquals("/api/manifest?device=pixel", requests[1].path)
    }

    @Test
    fun eventPushFailureKeepsOutboxAndContinuesToManifest() = runBlocking {
        failEvents = true
        manifestJson = manifest("a")
        store.addEvent(Events.finished("v1", "pixel"))
        val result = syncer().sync()
        assertFalse(result.ok)
        assertFalse(store.events.values.first().synced)
        assertEquals(1, result.manifest)
        assertEquals(1, store.items.size)
    }

    @Test
    fun manifestFailureAbortsAndKeepsLocalState() = runBlocking {
        failManifest = true
        store.upsert(listOf(item("keep")))
        val result = syncer().sync()
        assertFalse(result.ok)
        assertEquals(1, store.items.size)
        assertEquals(0, result.downloaded)
    }

    @Test
    fun downloadsMissingFilesAndQueuesDownloadedEvent() = runBlocking {
        manifestJson = manifest("a")
        val result = syncer().sync()
        assertTrue(result.errors.toString(), result.ok)
        assertEquals(1, result.downloaded)
        val item = store.items["a"]!!
        assertEquals("0123456789", File(item.audioPath!!).readText())
        assertTrue(File(item.transcriptPath!!).isFile)
        assertTrue(File(item.summaryPath!!).isFile)
        val downloaded = store.events.values.single { it.type == "downloaded" }
        assertEquals("a", downloaded.video)
        assertFalse(downloaded.synced)
    }

    @Test
    fun resumesPartialAudioWithRange() = runBlocking {
        manifestJson = manifest("a")
        val partial = File(files, "audio/a.mp3.part").apply { parentFile.mkdirs(); writeText("0123") }
        syncer().sync()
        val audioReq = requests.first { it.path!!.endsWith("audio.mp3") }
        assertEquals("bytes=4-", audioReq.getHeader("Range"))
        assertEquals("0123456789", File(store.items["a"]!!.audioPath!!).readText())
        assertFalse(partial.exists())
    }

    @Test
    fun doesNotRedownloadExistingAudio() = runBlocking {
        manifestJson = manifest("a")
        syncer().sync()
        val before = requests.size
        val result = syncer().sync()
        assertEquals(0, result.downloaded)
        // second sync: POST the queued "downloaded" event + GET manifest, no file fetches
        assertEquals(listOf("/api/feedback/events", "/api/manifest?device=pixel"), requests.drop(before).map { it.path })
    }

    @Test
    fun prunesOnlyAcceptedFinished() = runBlocking {
        manifestJson = manifest("a", "b")
        syncer().sync()
        val a = store.items["a"]!!
        val b = store.items["b"]!!
        store.upsert(listOf(a.copy(finished = true, positionS = 99.0), b.copy(finished = true)))
        store.addEvent(Events.finished("a", "pixel"))
        // b has a finished flag but its event never reached the outbox -> must stay
        manifestJson = manifest("b")
        val result = syncer().sync()
        assertTrue(result.errors.toString(), result.ok)
        assertEquals(1, result.pruned)
        assertFalse(File(a.audioPath!!).exists())
        assertTrue(File(b.audioPath!!).exists())
        assertNull(store.items["a"])
        assertEquals("b", store.items["b"]!!.id)
    }

    @Test
    fun failedPushMeansNoPrune() = runBlocking {
        manifestJson = manifest("a")
        syncer().sync()
        store.upsert(listOf(store.items["a"]!!.copy(finished = true)))
        store.addEvent(Events.finished("a", "pixel"))
        failEvents = true
        val result = syncer().sync()
        assertEquals(0, result.pruned)
        assertTrue(File(store.items["a"]!!.audioPath!!).exists())
    }

    @Test
    fun queuesOneProgressEventPerDirtyItem() = runBlocking {
        manifestJson = manifest("a")
        syncer().sync()
        store.upsert(listOf(store.items["a"]!!.copy(positionS = 33.0, positionDirty = true)))
        syncer().sync()
        val progress = store.events.values.filter { it.type == "progress" }
        assertEquals(1, progress.size)
        assertEquals(33.0, progress[0].posS!!, 1e-9)
        assertTrue(progress[0].synced)
        assertFalse(store.items["a"]!!.positionDirty)
        syncer().sync()
        assertEquals(1, store.events.values.count { it.type == "progress" })
    }

    @Test
    fun mergeKeepsLocalPlaybackStateAndTakesServerPositionForNewItems() {
        val local = listOf(item("a", positionS = 50.0).copy(title = "old"))
        val manifest = parseManifest(manifest("a", "b").replace("\"position_s\":0", "\"position_s\":20"))
        val merged = mergeManifest(local, manifest).associateBy { it.id }
        assertEquals(50.0, merged["a"]!!.positionS, 1e-9)
        assertEquals("T a", merged["a"]!!.title)
        assertEquals("/a/a.mp3", merged["a"]!!.audioPath)
        assertEquals(20.0, merged["b"]!!.positionS, 1e-9)
        assertNull(merged["b"]!!.audioPath)
    }

    @Test
    fun mergeCarriesPriorityAndSyncStoresItAndDownloadsInQueueOrder() = runBlocking {
        priorities["b"] = 1
        priorities["c"] = 5
        manifestJson = manifest("a", "b", "c")
        val merged = mergeManifest(emptyList(), parseManifest(manifestJson)).associateBy { it.id }
        assertNull(merged["a"]!!.priority)
        assertEquals(1, merged["b"]!!.priority)
        assertEquals(listOf(0, 1, 2), listOf("a", "b", "c").map { merged[it]!!.sortKey })
        val result = syncer().sync()
        assertTrue(result.errors.toString(), result.ok)
        assertEquals(1, store.items["b"]!!.priority)
        assertEquals(5, store.items["c"]!!.priority)
        assertNull(store.items["a"]!!.priority)
        // downloads follow the queue order (priority first), not the manifest position
        assertEquals(listOf("b", "c", "a"), requests.filter { it.path!!.endsWith("audio.mp3") }.map { it.path!!.split("/")[4] })
    }

    @Test
    fun resyncUpdatesPriorityAndKeepsLocalState() = runBlocking {
        manifestJson = manifest("a")
        syncer().sync()
        store.upsert(listOf(store.items["a"]!!.copy(positionS = 12.0)))
        priorities["a"] = 2
        manifestJson = manifest("a")
        syncer().sync()
        val a = store.items["a"]!!
        assertEquals(2, a.priority)
        assertEquals(12.0, a.positionS, 1e-9)
        assertTrue(File(a.audioPath!!).exists())
    }

    @Test
    fun storageCapStopsNewDownloads() = runBlocking {
        manifestJson = manifest("a", "b")
        val s = Syncer(ServerApi(OkHttpClient(), server.url("/").toString().trimEnd('/')), store, files, "pixel", maxAudioBytes = 15)
        val result = s.sync()
        assertEquals(1, result.downloaded)
        assertTrue(result.errors.any { it.contains("cap", ignoreCase = true) })
        assertNull(store.items["b"]!!.audioPath)
    }

    @Test
    fun verdictSkipPreMarksNewRowsButRespectsLocalUnskip() = runBlocking {
        verdicts["a"] = "skip"
        verdicts["b"] = "boost"
        manifestJson = manifest("a", "b")
        syncer().sync()
        assertTrue(store.items["a"]!!.skipped)
        assertEquals("skip", store.items["a"]!!.verdict)
        assertEquals("because", store.items["a"]!!.assessReason)
        assertFalse(store.items["b"]!!.skipped)
        assertEquals("boost", store.items["b"]!!.verdict)
        // no skip event for a server-side verdict: the server already knows
        assertTrue(store.events.values.none { it.type == "skip" })
        // user un-skips; the same verdict on the next sync must not re-skip
        store.upsert(listOf(store.items["a"]!!.copy(skipped = false)))
        syncer().sync()
        assertFalse(store.items["a"]!!.skipped)
        // verdict flips to skip on b later -> pre-marked once
        verdicts["b"] = "skip"
        manifestJson = manifest("a", "b")
        syncer().sync()
        assertTrue(store.items["b"]!!.skipped)
    }

    @Test
    fun unsummarizedItemDownloadsAudioToleratesMissingTextAndRetriesLater() = runBlocking {
        unsummarized += "a"
        manifestJson = manifest("a")
        val result = syncer().sync()
        assertTrue(result.errors.toString(), result.ok)          // 404 on text is not an error
        val a = store.items["a"]!!
        assertFalse(a.summarized)
        assertTrue(File(a.audioPath!!).exists())
        assertNull(a.transcriptPath)
        assertNull(a.summaryPath)
        assertEquals(1, store.events.values.count { it.type == "downloaded" })
        // summary appears server-side
        unsummarized -= "a"
        manifestJson = manifest("a")
        val again = syncer().sync()
        assertEquals(0, again.downloaded)                         // audio was not re-fetched
        val a2 = store.items["a"]!!
        assertTrue(a2.summarized)
        assertTrue(File(a2.transcriptPath!!).isFile)
        assertTrue(File(a2.summaryPath!!).isFile)
        assertEquals(1, store.events.values.count { it.type == "downloaded" })
    }

    @Test
    fun resyncKeepsSkippedFlagAndReordersWithoutLosingState() = runBlocking {
        manifestJson = manifest("a", "b")
        syncer().sync()
        store.upsert(listOf(store.items["a"]!!.copy(skipped = true, positionS = 7.0)))
        priorities["b"] = 1
        priorities["a"] = 2
        manifestJson = manifest("a", "b")
        syncer().sync()
        assertTrue(store.items["a"]!!.skipped)
        assertEquals(7.0, store.items["a"]!!.positionS, 1e-9)
        assertEquals(listOf("b", "a"), dev.vsum.listen.logic.queueOrder(store.items.values.toList()).map { it.id })
    }
}
