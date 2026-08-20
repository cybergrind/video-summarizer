package dev.vsum.listen

import dev.vsum.listen.logic.AskStatus
import dev.vsum.listen.logic.askRows
import dev.vsum.listen.logic.askStatus
import dev.vsum.listen.model.Events
import dev.vsum.listen.model.AudioUpload
import dev.vsum.listen.model.UploadKind
import dev.vsum.listen.model.UploadState
import dev.vsum.listen.logic.VoiceNoteStatus
import dev.vsum.listen.logic.hasOpenAsk
import dev.vsum.listen.logic.awaitingTranscript
import dev.vsum.listen.data.AUDIO_UPLOADS_V7_SQL
import dev.vsum.listen.model.RemoteEvent
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AskStatusTest {
    private fun done(ask: String, ts: String) = RemoteEvent("d-$ts", ts, "ask_done", ask = ask)
    private fun reopen(ask: String, ts: String) = RemoteEvent("r-$ts", ts, "ask_reopen", ask = ask)

    @Test
    fun openWithoutRemoteEventsDoneAfterDoneReopenedAfterReopen() {
        assertEquals(AskStatus.OPEN, askStatus("q", emptyList()))
        assertEquals(AskStatus.DONE, askStatus("q", listOf(done("q", "2026-08-21T10:00:00Z"))))
        assertEquals(AskStatus.OPEN, askStatus("q", listOf(done("q", "2026-08-21T10:00:00Z"), reopen("q", "2026-08-21T11:00:00Z"))))
        // latest by ts wins regardless of list order
        assertEquals(AskStatus.DONE, askStatus("q", listOf(done("q", "2026-08-22T10:00:00Z"), reopen("q", "2026-08-21T11:00:00Z"))))
        // other asks do not interfere
        assertEquals(AskStatus.OPEN, askStatus("q", listOf(done("other", "2026-08-22T10:00:00Z"))))
    }

    @Test
    fun sameTimestampLaterArrivalWins() {
        val ts = "2026-08-21T10:00:00Z"
        assertEquals(AskStatus.OPEN, askStatus("q", listOf(done("q", ts), reopen("q", ts).copy(id = "r2"))))
    }

    @Test
    fun rowsListOnlyAsksNewestFirstWithSyncFlag() {
        val a1 = Events.ask("d", "first", ts = "2026-08-20T10:00:00Z").copy(synced = true)
        val a2 = Events.ask("d", "second", video = "v", ts = "2026-08-21T10:00:00Z")
        val local = listOf(a1, Events.note("v", "d", "x"), a2, Events.tag("v", "d", "clickbait"))
        val rows = askRows(local, listOf(done(a1.id, "2026-08-21T12:00:00Z")))
        assertEquals(listOf("second", "first"), rows.map { it.event.text })
        assertEquals(AskStatus.OPEN, rows[0].status)
        assertFalse(rows[0].synced)
        assertEquals(AskStatus.DONE, rows[1].status)
        assertTrue(rows[1].synced)
    }

    @Test
    fun localReopenAfterRemoteDoneShowsOpenAndEncodesTheOriginalAskId() {
        val ask = Events.ask("d", "q", ts = "2026-08-20T10:00:00Z").copy(synced = true)
        val reopen = Events.askReopen("d", ask.id, ts = "2026-08-21T12:00:00Z")
        assertEquals("ask_reopen", reopen.type)
        assertEquals(ask.id, reopen.ask)
        assertEquals(null, reopen.video)
        val rows = askRows(listOf(ask, reopen), listOf(done(ask.id, "2026-08-21T11:00:00Z")))
        assertEquals(1, rows.size)                       // the reopen is not listed as an ask
        assertEquals(AskStatus.OPEN, rows[0].status)
        // a later remote done wins again
        assertEquals(AskStatus.DONE, askRows(listOf(ask, reopen), listOf(done(ask.id, "2026-08-22T11:00:00Z")))[0].status)
    }

    private fun audioAsk(id: String, ts: String, state: String = UploadState.PENDING, video: String? = null) =
        AudioUpload(id, video, "d", ts, 0.0, "/x/$id.m4a", state = state, kind = UploadKind.ASK)

    @Test
    fun audioAsksAreMergedWithTextAsksNewestFirst() {
        val text = Events.ask("d", "typed", ts = "2026-08-20T10:00:00Z").copy(synced = true)
        val pending = audioAsk("a1", "2026-08-21T10:00:00Z")
        val sent = audioAsk("a2", "2026-08-22T10:00:00Z", state = UploadState.UPLOADED, video = "v")
        val note = AudioUpload("n1", "v", "d", "2026-08-23T10:00:00Z", 1.0, "/x/n1.m4a", state = UploadState.UPLOADED)  // kind=note: not an ask
        val rows = askRows(listOf(text), emptyList(), listOf(pending, sent, note))
        assertEquals(listOf("a2", "a1", text.id), rows.map { it.event.id })
        assertEquals(VoiceNoteStatus.Transcribing, rows[0].audio)
        assertEquals("v", rows[0].event.video)
        assertTrue(rows[0].synced)
        assertEquals(VoiceNoteStatus.Queued, rows[1].audio)
        assertFalse(rows[1].synced)
        assertEquals(null, rows[2].audio)
        assertTrue(rows.all { it.status == AskStatus.OPEN })
        assertTrue(hasOpenAsk(listOf(text), emptyList(), listOf(sent)))
    }

    @Test
    fun audioAskTranscriptAndDoneAreReadBackByUploadId() {
        val sent = audioAsk("a2", "2026-08-22T10:00:00Z", state = UploadState.UPLOADED)
        val transcript = RemoteEvent("a2", "2026-08-22T10:00:05Z", "ask", text = "find rust async talks", lang = "en")
        var rows = askRows(emptyList(), listOf(transcript), listOf(sent))
        assertEquals(VoiceNoteStatus.Transcribed("find rust async talks", "en"), rows[0].audio)
        assertEquals("find rust async talks", rows[0].event.text)
        assertEquals(AskStatus.OPEN, rows[0].status)
        rows = askRows(emptyList(), listOf(transcript, done("a2", "2026-08-23T10:00:00Z")), listOf(sent))
        assertEquals(AskStatus.DONE, rows[0].status)
        assertFalse(hasOpenAsk(emptyList(), listOf(transcript, done("a2", "2026-08-23T10:00:00Z")), listOf(sent)))
        val rejected = askRows(emptyList(), emptyList(), listOf(sent.copy(state = UploadState.REJECTED, lastError = "HTTP 415: nope")))
        assertEquals(VoiceNoteStatus.Rejected("HTTP 415: nope"), rejected[0].audio)
    }

    @Test
    fun uploadKindDefaultsToNoteInModelAndMigration() {
        assertEquals(UploadKind.NOTE, AudioUpload("u", "v", "d", "t", 0.0, "/x").kind)
        assertTrue(AUDIO_UPLOADS_V7_SQL.contains("kind TEXT NOT NULL DEFAULT 'note'"))
        assertTrue("video becomes nullable for asks", Regex("video TEXT[,)]").containsMatchIn(AUDIO_UPLOADS_V7_SQL))
    }

    @Test
    fun audioAskTranscriptFallsBackToSameDeviceAndTsWhenTheServerMintsItsOwnId() {
        val sent = audioAsk("a2", "2026-08-22T10:00:00Z", state = UploadState.UPLOADED)
        val transcript = RemoteEvent("srv-1", "2026-08-22T10:00:00Z", "ask", device = "d", text = "thank you", lang = "en")
        val other = RemoteEvent("srv-2", "2026-08-22T10:00:00Z", "ask", device = "web", text = "someone else")
        val rows = askRows(emptyList(), listOf(other, transcript, done("srv-1", "2026-08-23T10:00:00Z")), listOf(sent))
        assertEquals("thank you", rows[0].event.text)
        assertEquals(AskStatus.DONE, rows[0].status)       // ask_done refers to the server's id
        assertTrue(awaitingTranscript(listOf(sent), listOf(other)).isNotEmpty())
        assertTrue(awaitingTranscript(listOf(sent), listOf(other, transcript)).isEmpty())
    }
}
