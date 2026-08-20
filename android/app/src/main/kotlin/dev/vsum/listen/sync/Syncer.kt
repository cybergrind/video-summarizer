package dev.vsum.listen.sync

import dev.vsum.listen.data.Item
import dev.vsum.listen.logic.pruneCandidates
import dev.vsum.listen.logic.queueOrder
import dev.vsum.listen.model.Events
import dev.vsum.listen.model.ManifestItem
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File

data class SyncResult(
    val pushed: Int = 0,
    val manifest: Int = 0,
    val downloaded: Int = 0,
    val pruned: Int = 0,
    val errors: List<String> = emptyList(),
) {
    val ok get() = errors.isEmpty()
}

const val ONE_GB = 1024L * 1024 * 1024
const val VERDICT_SKIP = "skip"

/** Merge a fresh manifest into local rows: server fields win, local files/playback state are kept. */
fun mergeManifest(local: List<Item>, manifest: List<ManifestItem>): List<Item> {
    val byId = local.associateBy { it.id }
    return manifest.mapIndexed { index, m ->
        val old = byId[m.id]
        Item(
            id = m.id, path = m.path, run = m.run, topic = m.topic, title = m.title, channel = m.channel,
            duration = m.duration ?: old?.duration, bytes = m.bytes,
            audioUrl = m.audioUrl, transcriptUrl = m.transcriptUrl, summaryUrl = m.summaryUrl,
            audioPath = old?.audioPath, transcriptPath = old?.transcriptPath, summaryPath = old?.summaryPath,
            positionS = if (old != null && old.positionS > 0) old.positionS else m.positionS,
            positionDirty = old?.positionDirty ?: false,
            finished = old?.finished ?: false, rating = old?.rating,
            notes = m.notes.joinToString("\n"), sortKey = index,
            views = m.views, published = m.published, priority = m.priority,
            // verdict "skip" pre-marks a row; a user's later un-skip survives re-syncs that repeat the same verdict
            skipped = when {
                old == null -> m.verdict == VERDICT_SKIP
                m.verdict == VERDICT_SKIP && old.verdict != VERDICT_SKIP -> true
                else -> old.skipped
            },
            summarized = m.summarized, verdict = m.verdict, rankerPriority = m.rankerPriority,
            reason = m.reason, assessReason = m.assessReason,
        )
    }
}

/**
 * The SYNC table of the plan: (0) queue one progress event per changed item, (1) POST outbox,
 * (2) GET manifest, (3) download missing files with Range resume, (4) prune accepted finished/skip.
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

        // 2. manifest (abort on failure: reads do not depend on writes, but nothing else can proceed)
        onStep("Fetching manifest")
        val manifest = try {
            api.manifest(device)
        } catch (e: Exception) {
            return@withContext SyncResult(pushed = pushed, errors = errors + "manifest: ${e.message}")
        }
        val local = store.items()
        val merged = queueOrder(mergeManifest(local, manifest))
        store.upsert(merged)
        // rows that left the manifest and have no local audio are just gone
        val manifestIds = manifest.map { it.id }.toSet()
        store.delete(local.filter { it.id !in manifestIds && it.audioPath == null }.map { it.id })

        // 3. download missing files. Audio is mandatory (error recorded); transcript/summary are opportunistic:
        //    they 404 while `summarized` is false and are retried on every later sync until they exist.
        var downloaded = 0
        var used = store.items().sumOf { if (it.audioPath != null) File(it.audioPath).length() else 0L }
        for ((i, item) in merged.withIndex()) {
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

        // 4. prune: only items whose finished/skip event the server accepted
        onStep("Cleaning up")
        val prune = pruneCandidates(store.items(), store.acceptedRetired())
        prune.forEach { item ->
            listOfNotNull(item.audioPath, item.transcriptPath, item.summaryPath).forEach { File(it).delete() }
        }
        store.delete(prune.map { it.id })

        SyncResult(pushed, manifest.size, downloaded, prune.size, errors)
    }
}
