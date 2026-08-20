package dev.vsum.listen

import dev.vsum.listen.logic.UploadOutcome
import dev.vsum.listen.logic.VoiceNoteStatus
import dev.vsum.listen.logic.afterUpload
import dev.vsum.listen.logic.awaitingTranscript
import dev.vsum.listen.logic.voiceNoteStatus
import dev.vsum.listen.model.AudioAck
import dev.vsum.listen.model.AudioUpload
import dev.vsum.listen.model.RemoteEvent
import dev.vsum.listen.model.UploadState
import dev.vsum.listen.model.parseRemoteEvents
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class UploadQueueTest {
    private val up = AudioUpload("u1", "v", "d", "2026-08-20T10:00:00Z", 42.0, "/x/u1.m4a")

    @Test
    fun acceptedMovesToUploadedAndKeepsServerPath() {
        val next = afterUpload(up, UploadOutcome.Accepted(AudioAck("u1", "accepted", "feedback/audio/abc.m4a")))
        assertEquals(UploadState.UPLOADED, next.state)
        assertEquals("feedback/audio/abc.m4a", next.remotePath)
        assertEquals(1, next.attempts)
        assertNull(next.lastError)
    }

    @Test
    fun knownReplyOnRetryIsAlsoUploaded() {
        assertEquals(UploadState.UPLOADED, afterUpload(up, UploadOutcome.Accepted(AudioAck("u1", "known"))).state)
    }

    @Test
    fun ioErrorAnd5xxStayPendingWithAttemptCount() {
        val a = afterUpload(up, UploadOutcome.Failed("timeout"))
        assertEquals(UploadState.PENDING, a.state)
        assertEquals("timeout", a.lastError)
        val b = afterUpload(a, UploadOutcome.Refused(503, "busy"))
        assertEquals(UploadState.PENDING, b.state)
        assertEquals(2, b.attempts)
        assertEquals(UploadState.PENDING, afterUpload(b, UploadOutcome.Refused(429, "slow down")).state)
    }

    @Test
    fun clientErrorsAreFinal() {
        for (code in listOf(413, 415, 422, 400)) {
            val r = afterUpload(up, UploadOutcome.Refused(code, "no"))
            assertEquals(UploadState.REJECTED, r.state)
            assertTrue(r.lastError!!.startsWith("HTTP $code"))
        }
    }

    @Test
    fun statusDerivation() {
        assertEquals(VoiceNoteStatus.Queued, voiceNoteStatus(up, null))
        val sent = up.copy(state = UploadState.UPLOADED)
        assertEquals(VoiceNoteStatus.Transcribing, voiceNoteStatus(sent, null))
        val ok = RemoteEvent("u1", "t", "audio_note", "v", text = "hello there", positionS = 42.0, lang = "en")
        assertEquals(VoiceNoteStatus.Transcribed("hello there", "en"), voiceNoteStatus(sent, ok))
        val failed = RemoteEvent("u1", "t", "audio_note", "v", text = "", error = "whisper died")
        assertEquals(VoiceNoteStatus.TranscriptionFailed("whisper died"), voiceNoteStatus(sent, failed))
        val pendingServer = RemoteEvent("u1", "t", "audio_note", "v", text = "")
        assertEquals(VoiceNoteStatus.Transcribing, voiceNoteStatus(sent, pendingServer))
        assertEquals(VoiceNoteStatus.Rejected("HTTP 413: big"), voiceNoteStatus(up.copy(state = UploadState.REJECTED, lastError = "HTTP 413: big"), ok))
    }

    @Test
    fun awaitingTranscriptListsOnlyUploadedWithoutText() {
        val sent = up.copy(state = UploadState.UPLOADED)
        val other = up.copy(id = "u2", state = UploadState.UPLOADED)
        val remote = listOf(RemoteEvent("u1", "t", "audio_note", "v", text = "done"))
        assertEquals(listOf("u2"), awaitingTranscript(listOf(up, sent, other), remote).map { it.id })
    }

    @Test
    fun parseRemoteEventsKeepsOnlyDisplayedTypesAndToleratesServerExtras() {
        val body = """[
          {"id":"a","ts":"t1","video":"v","device":"srv","type":"audio_note","audio_path":"feedback/audio/x.m4a","text":"hi","position_s":3,"lang":"en","received":"t2"},
          {"id":"b","ts":"t1","video":"v","device":"d","type":"progress","pos_s":5},
          {"id":"c","ts":"t3","video":null,"device":"web","type":"ask_done","ask":"q1"},
          {"id":"d","ts":"t3","device":"web","type":"ask_reopen","ask":"q1"}
        ]"""
        val parsed = parseRemoteEvents(body)
        assertEquals(listOf("a", "c", "d"), parsed.map { it.id })
        assertEquals("hi", parsed[0].text)
        assertEquals(3.0, parsed[0].positionS!!, 1e-9)
        assertEquals("q1", parsed[1].ask)
        assertNull(parsed[2].video)
    }

    @Test
    fun ackParse() {
        val ack = AudioAck.parse("""{"id":"u1","status":"accepted","audio_path":"feedback/audio/z.m4a"}""")
        assertEquals("accepted", ack.status)
        assertEquals("feedback/audio/z.m4a", ack.audio_path)
        assertNull(AudioAck.parse("""{"id":"u1","status":"known"}""").audio_path)
    }
}
