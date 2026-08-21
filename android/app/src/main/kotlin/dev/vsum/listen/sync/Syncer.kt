package dev.vsum.listen.sync

import dev.vsum.listen.data.Item
import dev.vsum.listen.logic.afterUpload
import dev.vsum.listen.logic.hasOpenAsk
import dev.vsum.listen.logic.listJson
import dev.vsum.listen.logic.retiredIds
import dev.vsum.listen.logic.UploadOutcome
import dev.vsum.listen.logic.evictionCandidates
import dev.vsum.listen.logic.queueOrder
import dev.vsum.listen.model.Events
import dev.vsum.listen.model.UploadState
import dev.vsum.listen.model.ManifestItem
import dev.vsum.listen.model.segmentsJson
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File
import java.time.Instant

data class SyncResult(
    val pushed: Int = 0,
    val uploaded: Int = 0,
    val manifest: Int = 0,
    val downloaded: Int = 0,
    val pruned: Int = 0,
    val errors: List<String> = emptyList(),
) {
    val ok get() = errors.isEmpty()
}

const val ONE_GB = 1024L * 1024 * 1024
const val VERDICT_SKIP = "skip"

/** Merge a fresh manifest into local rows: server fields win, local files/playback state are kept; addedAt is the server's queue time when it sends one (overwriting any phone stamp), else the first local sighting ([now] for a new id). */
fun mergeManifest(local: List<Item>, manifest: List<ManifestItem>, now: Instant = Instant.now()): List<Item> {
    val byId = local.associateBy { it.id }
    val addedNow = now.toString()
    return manifest.mapIndexed { index, m ->
        val old = byId[m.id]
        Item(
            id = m.id, path = m.path, run = m.run, topic = m.topic, title = m.title, channel = m.channel,
            duration = m.duration ?: old?.duration, bytes = m.bytes,
            audioUrl = m.audioUrl, transcriptUrl = m.transcriptUrl, summaryUrl = m.summaryUrl,
            audioPath = old?.audioPath, transcriptPath = old?.transcriptPath, summaryPath = old?.summaryPath,
            positionS = if (old != null && old.positionS > 0) old.positionS else m.positionS,
            positionDirty = old?.positionDirty ?: false,
            finished = old?.finished ?: false, rating = old?.rating ?: m.rating,  // local first: it is the newest
            notes = m.notes.joinToString("\n"), sortKey = index,
            views = m.views, published = m.published, publishedAt = m.publishedAt, priority = m.priority,
            // verdict "skip" pre-marks a row; a user's later un-skip survives re-syncs that repeat the same verdict
            skipped = when {
                old == null -> m.verdict == VERDICT_SKIP
                m.verdict == VERDICT_SKIP && old.verdict != VERDICT_SKIP -> true
                else -> old.skipped
            },
            summarized = m.summarized, verdict = m.verdict, rankerPriority = m.rankerPriority,
            reason = m.reason, assessReason = m.assessReason,
            tags = old?.tags ?: "", disputed = old?.disputed ?: false,
            reasonTags = listJson(m.reasonTags), assessTags = listJson(m.assessTags), overlaps = listJson(m.overlaps), links = listJson(m.links),
            segments = segmentsJson(m.segments),
            addedAt = m.addedAt ?: old?.addedAt?.takeIf { it.isNotBlank() } ?: addedNow,
        )
    }
}

/**
 * The SYNC table of the plan: (0) queue one progress event per changed item, (1) POST outbox,
 * (1b) POST pending voice notes (multipart, idempotent by id) and (1c) read back transcripts / ask statuses,
 * (2) GET manifest, (2b) evict audio of retired / skipped / dropped rows, (3) download missing files with Range resume.
 * Every step is independent; a failure is recorded and state is kept.
 */
class Syncer(
    private val api: ServerApi,
    private val store: SyncStore,
    private val filesDir: File,
    private val device: String,
    private val maxAudioBytes: Long = ONE_GB,
) {
    suspend fun sync(onStep: (String) -> Unit = {}): SyncResult = withContext(Dispatchers.IO) {
        val errors = mutableListOf<String>()

        // 0. latest position per item, one progress event per item per sync
        val dirty = store.items().filter { it.positionDirty && it.positionS > 0 }
        dirty.forEach { store.addEvent(Events.progress(it.id, device, it.positionS)) }
        store.upsert(dirty.map { it.copy(positionDirty = false) })

        // 1. push outbox
        onStep("Sending feedback")
        var pushed = 0
        val pending = store.pendingEvents()
        if (pending.isNotEmpty()) {
            try {
                val accepted = api.postEvents(pending)
                store.markSynced(accepted)
                pushed = accepted.size
            } catch (e: Exception) {
                errors += "feedback: ${e.message}"
            }
        }

        // 1b. voice notes: each pending upload once per sync; the state machine decides retry vs. give up
        var uploaded = 0
        val pendingUploads = store.pendingUploads()
        if (pendingUploads.isNotEmpty()) onStep("Uploading ${pendingUploads.size} voice notes")
        for (up in pendingUploads) {
            val file = File(up.localPath)
            // a recording that vanished from disk can never be sent: treat it like a permanent refusal
            val outcome = if (file.exists()) api.postAudio(up, file) else UploadOutcome.Refused(400, "recording missing")
            val next = afterUpload(up, outcome)
            store.saveUpload(next)
            when (next.state) {
                UploadState.UPLOADED -> { uploaded++; file.delete() }
                UploadState.REJECTED -> { errors += "voice note ${up.id.take(8)}: ${next.lastError}"; file.delete() }
                else -> errors += "voice note ${up.id.take(8)}: ${next.lastError}"
            }
        }

        // 1c. read back what the server derived: audio_note transcripts, ask_done / ask_reopen, foreign disputes.
        //     Always while some ask of ours is not known to be done (even one flushed a moment ago), so an ask-only
        //     device still learns about ask_done.
        val remoteBefore = store.remoteEvents()
        val uploads = store.uploads()
        if (uploads.isNotEmpty() || hasOpenAsk(store.asks(), remoteBefore, uploads) || remoteBefore.isNotEmpty() || uploaded > 0) {
            try {
                store.saveRemoteEvents(api.events())
            } catch (e: Exception) {
                errors += "events: ${e.message}"
            }
        }

        // 2. manifest (abort on failure: reads do not depend on writes, but nothing else can proceed)
        onStep("Fetching manifest")
        val manifest = try {
            api.manifest(device)
        } catch (e: Exception) {
            return@withContext SyncResult(pushed = pushed, uploaded = uploaded, errors = errors + "manifest: ${e.message}")
        }
        val local = store.items()
        val merged = queueOrder(mergeManifest(local, manifest))
        store.upsert(merged)
        val manifestIds = manifest.map { it.id }.toSet()
        // rows that left the manifest and have no local audio are just gone
        store.delete(local.filter { it.id !in manifestIds && it.audioPath == null }.map { it.id })

        // 2b. evict before downloading so the freed quota is available to this sync: retired (accepted finished/skip
        //     not followed by a dispute), skipped locally, or dropped from the manifest. Rows still in the manifest
        //     keep their row with the paths cleared (an un-skip re-downloads next sync); the rest are deleted.
        onStep("Cleaning up")
        val retired = retiredIds(store.retirementEvents(), store.remoteEvents())
        val evicted = evictionCandidates(store.items(), manifestIds, retired)
        evicted.forEach { item ->
            listOfNotNull(item.audioPath, item.transcriptPath, item.summaryPath).forEach { File(it).delete() }
        }
        store.delete(evicted.filter { it.id !in manifestIds }.map { it.id })
        store.upsert(evicted.filter { it.id in manifestIds }.map { it.copy(audioPath = null, transcriptPath = null, summaryPath = null) })
        val evictedIds = evicted.map { it.id }.toSet()

        // 3. download missing files. Audio is mandatory (error recorded); transcript/summary are opportunistic:
        //    they 404 while `summarized` is false and are retried on every later sync until they exist.
        var downloaded = 0
        var used = store.items().sumOf { if (it.audioPath != null) File(it.audioPath).length() else 0L }
        val current = store.items().associateBy { it.id }
        for ((i, item) in merged.map { current[it.id] ?: it }.withIndex()) {
            // skipped / retired rows are not (re)downloaded: that would undo the eviction above
            if (item.skipped || item.id in retired || item.id in evictedIds) continue
            val audio = File(filesDir, "audio/${item.id}.mp3")
            val transcript = File(filesDir, "text/${item.id}.transcript.json")
            val summary = File(filesDir, "text/${item.id}.summary.html")
            var row = item
            if (row.audioPath == null) {
                if (used + item.bytes > maxAudioBytes) {
                    errors += "storage cap reached (${used / 1024 / 1024} MB); not downloading more"
                    break
                }
                onStep("Downloading ${i + 1}/${merged.size}: ${item.title}")
                try {
                    api.download(item.audioUrl, audio)
                    row = row.copy(audioPath = audio.path)
                    store.upsert(listOf(row))
                    store.addEvent(Events.downloaded(item.id, device))
                    used += audio.length()
                    downloaded++
                } catch (e: Exception) {
                    errors += "download ${item.id}: ${e.message}"
                    continue
                }
            }
            if (row.transcriptPath == null) {
                if (transcript.exists() || runCatching { api.download(item.transcriptUrl, transcript) }.isSuccess) {
                    row = row.copy(transcriptPath = transcript.path)
                }
            }
            if (row.summaryPath == null) {
                if (summary.exists() || runCatching { api.download(item.summaryUrl, summary) }.isSuccess) {
                    row = row.copy(summaryPath = summary.path)
                }
            }
            if (row != item) store.upsert(listOf(row))
        }

        SyncResult(pushed, uploaded, manifest.size, downloaded, evicted.size, errors)
    }
}
