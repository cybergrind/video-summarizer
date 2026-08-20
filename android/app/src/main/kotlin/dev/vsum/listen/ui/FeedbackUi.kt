package dev.vsum.listen.ui

import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.PressInteraction
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material3.Slider
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import dev.vsum.listen.logic.HoldAction
import dev.vsum.listen.logic.HoldEvent
import dev.vsum.listen.logic.HoldGesture
import dev.vsum.listen.logic.MicState
import dev.vsum.listen.logic.micLabel
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.vsum.listen.data.Item
import dev.vsum.listen.logic.AskStatus
import dev.vsum.listen.logic.VoiceNoteStatus
import dev.vsum.listen.logic.askRows
import dev.vsum.listen.logic.formatClock
import dev.vsum.listen.logic.isDisputable
import dev.vsum.listen.logic.tagsOf
import dev.vsum.listen.logic.verdictInfo
import dev.vsum.listen.logic.voiceNoteStatus
import dev.vsum.listen.model.TAGS
import dev.vsum.listen.player.RecordResult
import dev.vsum.listen.player.VoiceRecorder
import dev.vsum.listen.model.UploadKind

/**
 * Per-item feedback sheet (queue row long-press / ⋯, player "Feedback" button): rating, tag chips, text note with the
 * playback position, hold-to-record voice note, transcripts read back from the server, ask-about-this, dispute.
 */
@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun FeedbackSheet(vm: ListenViewModel, item: Item, all: List<Item>, onDismiss: () -> Unit) {
    val uploads by vm.uploads.collectAsStateWithLifecycle()
    val remote by vm.remoteEvents.collectAsStateWithLifecycle()
    var rating by remember(item.id) { mutableFloatStateOf((item.rating ?: 5).toFloat()) }
    var noteText by remember(item.id) { mutableStateOf("") }
    var askText by remember(item.id) { mutableStateOf("") }
    var disputeText by remember(item.id) { mutableStateOf<String?>(null) }
    LaunchedEffect(item.id) { vm.refreshTranscripts(item.id) }
    ModalBottomSheet(onDismissRequest = onDismiss) {
        Column(Modifier.padding(16.dp, 0.dp, 16.dp, 32.dp).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(item.title, style = MaterialTheme.typography.titleMedium, maxLines = 2)
            VerdictBlock(item, all)
            if (isDisputable(item)) {
                if (disputeText == null) OutlinedButton(onClick = { disputeText = "" }) { Text("Disagree with \"${item.verdict}\"") }
                else {
                    val overlaps = verdictInfo(item, all).disputedOverlaps
                    if (overlaps.isNotEmpty()) {
                        Text("You are disputing the overlap with: " + overlaps.joinToString("; "), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.secondary)
                    }
                    OutlinedTextField(disputeText!!, { disputeText = it }, label = { Text("Why? (optional)") }, modifier = Modifier.fillMaxWidth())
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(onClick = { vm.dispute(item, disputeText); disputeText = null }) { Text("Send dispute") }
                        TextButton(onClick = { disputeText = null }) { Text("Cancel") }
                    }
                }
            }
            HorizontalDivider()
            Text("Rating: ${rating.toInt()}", style = MaterialTheme.typography.bodyMedium)
            // every step is offered; the view model sends one rating event once the slider rested (or when the sheet closes)
            Slider(value = rating, onValueChange = { rating = it; vm.rate(item, it.toInt()) }, valueRange = 1f..10f, steps = 8, onValueChangeFinished = { vm.rate(item, rating.toInt()) })
            val tags = tagsOf(item)
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                TAGS.forEach { tag ->
                    FilterChip(selected = tag in tags, onClick = { vm.toggleTag(item, tag, tag !in tags) }, label = { Text(tag) })
                }
            }
            HorizontalDivider()
            val position = vm.positionOf(item)
            OutlinedTextField(noteText, { noteText = it }, label = { Text("Note at ${formatClock(position)}") }, modifier = Modifier.fillMaxWidth())
            Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Button(onClick = { vm.note(item, noteText, position); noteText = "" }, enabled = noteText.isNotBlank()) { Text("Add note") }
                Spacer(Modifier.weight(1f))
                RecordButton(vm, item, UploadKind.NOTE)
            }
            val mine = uploads.filter { it.video == item.id }
            if (mine.isNotEmpty()) {
                Text("Voice notes", style = MaterialTheme.typography.labelLarge)
                val byId = remote.associateBy { it.id }
                mine.forEach { up ->
                    val status = voiceNoteStatus(up, byId[up.id])
                    val line = when (status) {
                        VoiceNoteStatus.Queued -> "queued for upload"
                        is VoiceNoteStatus.Rejected -> "rejected: ${status.why}"
                        VoiceNoteStatus.Transcribing -> "transcribing…"
                        is VoiceNoteStatus.Transcribed -> status.text
                        is VoiceNoteStatus.TranscriptionFailed -> "transcription failed: ${status.why}"
                    }
                    Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
                        Text("🎤 ${formatClock(up.positionS)}  $line", style = MaterialTheme.typography.bodySmall, modifier = Modifier.weight(1f))
                        if (status is VoiceNoteStatus.Transcribed) TextButton(onClick = { noteText = status.text }) { Text("Correct") }
                    }
                }
            }
            if (item.notes.isNotBlank()) Text("Notes: ${item.notes}", style = MaterialTheme.typography.bodySmall)
            HorizontalDivider()
            OutlinedTextField(askText, { askText = it }, label = { Text("Ask about this video") }, modifier = Modifier.fillMaxWidth())
            Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Button(onClick = { vm.ask(askText, item.id); askText = "" }, enabled = askText.isNotBlank()) { Text("Ask") }
                Spacer(Modifier.weight(1f))
                RecordButton(vm, item, UploadKind.ASK)   // spoken ask about this video
            }
        }
    }
}

/**
 * The hold-to-record control wired to the view model: pauses/resumes playback around the hold
 * ([ListenViewModel.recordingStarted] / [ListenViewModel.recordingEnded]) and queues the clip as a voice note on [item]
 * or as an audio ask ([kind] = [UploadKind.ASK]; [item] null = not tied to a video). position_s = position at record start.
 */
@Composable
fun RecordButton(vm: ListenViewModel, item: Item?, kind: String) {
    HoldToRecordButton(
        vm.micState, onNeedPermission = { vm.micPressed() }, onFailed = { vm.toast = it },
        onStart = { (item?.let { vm.positionOf(it) } ?: 0.0).also { vm.recordingStarted() } }, onEnd = { vm.recordingEnded() },
        label = if (kind == UploadKind.ASK) "ask" else "note",
    ) { file, positionS -> vm.addVoiceNote(item, file, positionS, kind) }
}

/**
 * Press and hold to record; release to stop. Without RECORD_AUDIO it is a plain button whose click asks the activity
 * for the permission (or opens app settings once the system refuses to ask) — see [dev.vsum.listen.logic.micState].
 *
 * The hold is read from the Button's own [MutableInteractionSource] (Press / Release / Cancel): a `pointerInput`
 * wrapped around the Button never fires, because the Button's clickable consumes the down event first. Dropped clips
 * and recorder failures are reported through [onFailed] instead of vanishing.
 *
 * [onStart] runs before the recorder starts and returns the playback position the clip is stamped with (it pauses
 * playback, so it must be read first); [onEnd] runs after every end of a hold — clip, dropped, failed start, dispose —
 * and resumes playback where appropriate. [onRecorded] gets the clip and that start position.
 */
@Composable
fun HoldToRecordButton(
    state: MicState, onNeedPermission: () -> Unit, onFailed: (String) -> Unit,
    onStart: () -> Double = { 0.0 }, onEnd: () -> Unit = {}, label: String = "note", onRecorded: (java.io.File, Double) -> Unit,
) {
    val context = LocalContext.current
    val recorder = remember { VoiceRecorder(context) }
    var recording by remember { mutableStateOf(false) }
    var startPositionS by remember { mutableStateOf(0.0) }
    if (state != MicState.READY) {
        Button(onClick = onNeedPermission) { Text(micLabel(state, recording = false, label), fontSize = 14.sp) }
        return
    }
    val interactions = remember { MutableInteractionSource() }
    val gesture = remember { HoldGesture() }
    LaunchedEffect(interactions) {
        interactions.interactions.collect { i ->
            val event = when (i) {
                is PressInteraction.Press -> HoldEvent.PRESS
                is PressInteraction.Release -> HoldEvent.RELEASE
                is PressInteraction.Cancel -> HoldEvent.CANCEL
                else -> return@collect
            }
            when (gesture.on(event)) {
                HoldAction.START -> {
                    startPositionS = onStart()
                    val error = recorder.start()
                    recording = error == null
                    if (error != null) { gesture.on(HoldEvent.CANCEL); onEnd(); onFailed("recording failed: $error") }
                }
                HoldAction.STOP -> {
                    recording = false
                    val r = recorder.stop()
                    onEnd()
                    when (r) {
                        is RecordResult.Clip -> onRecorded(r.file, startPositionS)
                        is RecordResult.Dropped -> onFailed("recording dropped: ${r.why}")
                    }
                }
                HoldAction.NONE -> Unit
            }
        }
    }
    DisposableEffect(recorder) { onDispose { if (recorder.isRecording) { recorder.stop(); onEnd() } } }
    Button(onClick = {}, interactionSource = interactions) { Text(micLabel(state, recording, label), fontSize = 14.sp) }
}

@Composable
fun AskDialog(onDismiss: () -> Unit, record: @Composable () -> Unit = {}, onAsk: (String) -> Unit) {
    var text by remember { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Ask") },
        text = {
            Column {
                Text("What should the research agents look for? (not tied to a video)", style = MaterialTheme.typography.bodySmall)
                Spacer(Modifier.height(8.dp))
                OutlinedTextField(text, { text = it }, modifier = Modifier.fillMaxWidth(), minLines = 2)
                Spacer(Modifier.height(8.dp))
                Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
                    Text("…or say it:", style = MaterialTheme.typography.bodySmall, modifier = Modifier.weight(1f))
                    record()   // hold to record an audio ask; queued on release, the dialog stays open
                }
            }
        },
        confirmButton = { Button(onClick = { onAsk(text) }, enabled = text.isNotBlank()) { Text("Send") } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

/** Asks sent from this device with open/done status (from ask_done / ask_reopen read back on sync). */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AsksScreen(vm: ListenViewModel) {
    val asks by vm.asks.collectAsStateWithLifecycle()
    val remote by vm.remoteEvents.collectAsStateWithLifecycle()
    val uploads by vm.uploads.collectAsStateWithLifecycle()
    val items by vm.items.collectAsStateWithLifecycle()
    val rows = askRows(asks, remote, uploads)
    LaunchedEffect(Unit) { vm.refreshAskTranscripts() }
    Scaffold(topBar = {
        TopAppBar(
            title = { Text("Asks") },
            navigationIcon = { TextButton(onClick = { vm.screen = Screen.Queue }) { Text("←") } },
            actions = { TextButton(onClick = { vm.askDialog = true }) { Text("Ask") } },
        )
    }) { pad ->
        // pull down = Sync (events up, asks / ask_done read back); an empty list is still pullable
        PullToRefreshBox(isRefreshing = vm.pullRefresh.refreshing, onRefresh = { vm.pullRefresh.onPull() }, modifier = Modifier.padding(pad).fillMaxSize()) {
        LazyColumn(Modifier.fillMaxSize()) {
            if (rows.isEmpty()) item { Text("No asks yet. Use Ask in the top bar. Pull down to sync.", Modifier.padding(16.dp)) }
            items(rows, key = { it.event.id }) { row ->
                Column(Modifier.fillMaxWidth().padding(16.dp, 10.dp)) {
                    // audio asks show their clip state until the transcript comes back as an `ask` event with the upload's id
                    val text = when (val a = row.audio) {
                        null, is VoiceNoteStatus.Transcribed -> row.event.text.orEmpty()
                        VoiceNoteStatus.Queued -> "🎤 queued for upload"
                        VoiceNoteStatus.Transcribing -> "🎤 transcribing…"
                        is VoiceNoteStatus.Rejected -> "🎤 rejected: ${a.why}"
                        is VoiceNoteStatus.TranscriptionFailed -> "🎤 transcription failed: ${a.why}"
                    }
                    Text(text, style = MaterialTheme.typography.bodyLarge)
                    val about = row.event.video?.let { v -> items.firstOrNull { it.id == v }?.title ?: v }
                    Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
                        Text(
                            listOfNotNull(
                                if (row.status == AskStatus.DONE) "done" else "open",
                                if (row.audio != null) "voice" else null,
                                if (!row.synced) "not sent yet" else null,
                                row.event.ts.take(10),
                                about?.let { "about: $it" },
                            ).joinToString("  ·  "),
                            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.secondary, modifier = Modifier.weight(1f),
                        )
                        // done asks can be sent back to research: ask_reopen {ask: <original id>}
                        if (row.status == AskStatus.DONE) TextButton(onClick = { vm.reopenAsk(row.event) }) { Text("Reopen") }
                    }
                }
                HorizontalDivider()
            }
        }
        }
    }
}
