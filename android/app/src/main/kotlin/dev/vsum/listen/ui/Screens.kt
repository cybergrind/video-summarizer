package dev.vsum.listen.ui

import dev.vsum.listen.model.UploadKind
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.vsum.listen.data.Item
import dev.vsum.listen.logic.ageLabel
import dev.vsum.listen.logic.formatClock
import dev.vsum.listen.logic.formatCompact
import dev.vsum.listen.logic.formatUnplayed
import dev.vsum.listen.logic.isDisputable
import dev.vsum.listen.logic.isPlayable
import dev.vsum.listen.logic.QueueSort
import dev.vsum.listen.logic.SortMode
import dev.vsum.listen.logic.unplayedSeconds
import dev.vsum.listen.logic.viewsRatio
import dev.vsum.listen.player.playerItemId
import kotlinx.coroutines.delay
import java.io.File

@Composable
fun ListenUi(vm: ListenViewModel) {
    when (val s = vm.screen) {
        Screen.Queue -> QueueScreen(vm)
        is Screen.Player -> PlayerScreen(vm, s.id)
        is Screen.Summary -> SummaryScreen(vm, s.id)
        Screen.Settings -> SettingsScreen(vm)
        Screen.Asks -> AsksScreen(vm)
    }
    // system back: one step up the (flat) screen stack instead of leaving the app
    BackHandler(enabled = vm.screen != Screen.Queue) { vm.back() }
    val items by vm.items.collectAsStateWithLifecycle()
    vm.feedbackFor?.let { id ->
        val item = items.firstOrNull { it.id == id }
        if (item == null) vm.feedbackFor = null else FeedbackSheet(vm, item, items) { vm.flushRating(); vm.feedbackFor = null }
    }
    if (vm.askDialog) AskDialog(onDismiss = { vm.askDialog = false }, record = { RecordButton(vm, null, UploadKind.ASK) }) { vm.ask(it); vm.askDialog = false }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun QueueScreen(vm: ListenViewModel) {
    val items by vm.items.collectAsStateWithLifecycle()
    val pending by vm.pendingEvents.collectAsStateWithLifecycle()
    val pendingUploads by vm.pendingUploads.collectAsStateWithLifecycle()
    val sort by vm.sort.collectAsStateWithLifecycle()
    val playable = items.filter { !it.skipped }
    val unplayed = formatUnplayed(unplayedSeconds(playable))
    val skippedCount = items.count { it.skipped }
    val resume = vm.resumeItem()
    Scaffold(topBar = {
        TopAppBar(
            title = { Text("Listen queue") },
            actions = {
                TextButton(onClick = { vm.askDialog = true }) { Text("Ask") }
                TextButton(onClick = { vm.screen = Screen.Asks }) { Text("Asks") }
                TextButton(onClick = { vm.screen = Screen.Settings }) { Text("⚙") }
            },
        )
    }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize()) {
            Column(Modifier.padding(16.dp, 12.dp)) {
                Text("$unplayed unplayed" + if (skippedCount > 0) "  ·  $skippedCount skipped" else "", style = MaterialTheme.typography.titleLarge)
                Text(
                    "Last sync: ${vm.lastSync ?: "never"}  ·  $pending events pending" + (if (pendingUploads > 0) "  ·  $pendingUploads voice notes pending" else ""),
                    style = MaterialTheme.typography.bodySmall,
                )
                Spacer(Modifier.height(8.dp))
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Button(onClick = { vm.sync() }, enabled = !vm.syncing) { Text(if (vm.syncing) "Syncing…" else "Sync") }
                    Spacer(Modifier.padding(8.dp))
                    Text(vm.syncStep, style = MaterialTheme.typography.bodySmall)
                }
                SortBar(sort) { vm.setSort(it) }
                if (resume != null) {
                    Spacer(Modifier.height(8.dp))
                    ContinueCard(resume, vm.controller != null) { vm.playAll() }
                }
            }
            HorizontalDivider()
            if (items.isEmpty()) {
                Text("Nothing yet. Press Sync.", Modifier.padding(16.dp), color = MaterialTheme.typography.bodyMedium.color)
            }
            val maxViews = items.mapNotNull { it.views }.maxOrNull()
            LazyColumn(state = vm.queueListState) {
                items(items, key = { it.id }) { item ->
                    QueueRow(
                        item, items, maxViews, onClick = { vm.play(item) }, onToggleSkip = { vm.setSkipped(item, !item.skipped) },
                        onFeedback = { vm.feedbackFor = item.id }, onDispute = { vm.dispute(item) },
                    )
                }
            }
        }
    }
}

/** Sort control: priority (default) · rating · age, each tap-able again to reverse. */
@Composable
private fun SortBar(sort: QueueSort, onChange: (QueueSort) -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text("Sort:", style = MaterialTheme.typography.labelSmall)
        SortMode.entries.forEach { mode ->
            val active = sort.mode == mode
            val label = when (mode) { SortMode.PRIORITY -> "priority"; SortMode.RATING -> "rating"; SortMode.AGE -> "age" }
            TextButton(
                onClick = { onChange(if (active) sort.copy(reversed = !sort.reversed) else QueueSort(mode)) },
                contentPadding = PaddingValues(horizontal = 6.dp, vertical = 0.dp),
            ) {
                Text(
                    if (active) label + (if (sort.reversed) " ▲" else " ▼") else label,
                    style = MaterialTheme.typography.labelSmall, fontWeight = if (active) FontWeight.Bold else FontWeight.Normal,
                )
            }
        }
    }
}

/** The prominent resume entry point: "Continue" when the item has a saved position, "Play all" otherwise. */
@Composable
private fun ContinueCard(item: Item, enabled: Boolean, onClick: () -> Unit) {
    val resuming = item.positionS > 1
    Card(Modifier.fillMaxWidth().clickable(enabled = enabled, onClick = onClick)) {
        Row(Modifier.padding(16.dp, 12.dp), verticalAlignment = Alignment.CenterVertically) {
            Text("▶", fontSize = 28.sp, modifier = Modifier.padding(end = 16.dp))
            Column(Modifier.weight(1f)) {
                Text(if (resuming) "Continue" else "Play all", style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.Bold)
                Text(item.title, style = MaterialTheme.typography.bodyMedium, maxLines = 2)
                Text(
                    if (resuming) "from ${formatClock(item.positionS)}" + (item.duration?.let { " of ${formatClock(it)}" } ?: "")
                    else "from the start, in queue order",
                    style = MaterialTheme.typography.bodySmall,
                )
            }
        }
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun QueueRow(item: Item, all: List<Item>, maxViews: Long?, onClick: () -> Unit, onToggleSkip: () -> Unit, onFeedback: () -> Unit, onDispute: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().alpha(if (item.skipped) 0.4f else 1f),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(
            // tap = play, long-press = feedback sheet (also reachable from the ⋯ button for rows that are not playable)
            Modifier.weight(1f).combinedClickable(onClick = { if (isPlayable(item)) onClick() }, onLongClick = onFeedback).padding(16.dp, 10.dp),
        ) {
            Text(item.title, style = MaterialTheme.typography.bodyLarge, maxLines = 2)
            val status = when {
                item.skipped -> "skipped"
                item.finished -> "done"
                item.audioPath != null -> "downloaded"
                else -> "not downloaded"
            }
            Text(
                listOfNotNull(item.channel, ageLabel(item.published), item.duration?.let { formatClock(it) }, status)
                    .joinToString("  ·  "),
                style = MaterialTheme.typography.bodySmall,
            )
            VerdictBlock(item, all, extra = if (!item.summarized) "no summary yet" else null, compact = true) {
                if (isDisputable(item)) TextButton(onClick = onDispute, contentPadding = PaddingValues(horizontal = 6.dp, vertical = 0.dp)) { Text("Disagree", style = MaterialTheme.typography.labelSmall) }
            }
            ViewsMeter(item.views, maxViews)
            val dur = item.duration
            if (dur != null && dur > 0) {
                Spacer(Modifier.height(4.dp))
                LinearProgressIndicator(
                    progress = { (item.positionS / dur).toFloat().coerceIn(0f, 1f) },
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
        IconButton(onClick = onFeedback) { Text("⋯", fontSize = 22.sp) }
        // skip toggle: ⊘ = skip & don't come back, ↺ = put it back in the queue
        IconButton(onClick = onToggleSkip, modifier = Modifier.padding(end = 4.dp)) {
            Text(if (item.skipped) "↺" else "⊘", fontSize = 22.sp)
        }
    }
    HorizontalDivider()
}

@Composable
private fun ViewsMeter(views: Long?, maxViews: Long?) {
    val text = formatCompact(views) ?: return
    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 2.dp)) {
        Text("$text views", style = MaterialTheme.typography.labelSmall, modifier = Modifier.width(76.dp))
        Box(
            Modifier.weight(1f).height(4.dp).clip(RoundedCornerShape(2.dp))
                .background(MaterialTheme.colorScheme.surfaceVariant),
        ) {
            Box(
                Modifier.fillMaxWidth(viewsRatio(views, maxViews)).height(4.dp)
                    .background(MaterialTheme.colorScheme.tertiary),
            )
        }
    }
}

private val SPEEDS = listOf(1.0f, 1.25f, 1.5f, 1.75f, 2.0f)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PlayerScreen(vm: ListenViewModel, openedId: String) {
    val items by vm.items.collectAsStateWithLifecycle()
    val nowPlaying by vm.nowPlaying.id.collectAsStateWithLifecycle()
    // everything below derives from the item that is playing (auto-advance, Next, notification), not the opened id
    val id = playerItemId(nowPlaying, openedId)
    val item = items.firstOrNull { it.id == id }
    val controller = vm.controller
    var positionMs by remember { mutableLongStateOf(0L) }
    var durationMs by remember { mutableLongStateOf(0L) }
    var playing by remember { mutableStateOf(false) }
    var speed by remember { mutableFloatStateOf(1.0f) }
    var confirmSkip by remember { mutableStateOf(false) }
    LaunchedEffect(controller) {
        while (true) {
            controller?.let {
                positionMs = it.currentPosition
                durationMs = it.duration.coerceAtLeast(0)
                playing = it.isPlaying
                speed = it.playbackParameters.speed
            }
            delay(500)
        }
    }
    Scaffold(topBar = {
        TopAppBar(
            title = { Text(item?.title ?: "Player", maxLines = 1) },
            navigationIcon = { TextButton(onClick = { vm.screen = Screen.Queue }) { Text("←") } },
        )
    }) { pad ->
        if (item == null) {
            Text("Item gone", Modifier.padding(pad).padding(16.dp)); return@Scaffold
        }
        if (confirmSkip) {
            AlertDialog(
                onDismissRequest = { confirmSkip = false },
                title = { Text("Skip and don't come back?") },
                text = { Text("The server retires this video; it leaves the queue after the next sync. Use Next to just move on.") },
                confirmButton = { Button(onClick = { confirmSkip = false; vm.skip(item) }) { Text("Skip for good") } },
                dismissButton = { TextButton(onClick = { confirmSkip = false }) { Text("Cancel") } },
            )
        }
        Column(
            Modifier.padding(pad).padding(16.dp).fillMaxSize().verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text(item.title, style = MaterialTheme.typography.titleMedium)
            Text(
                listOfNotNull(item.channel ?: item.run, ageLabel(item.published), formatCompact(item.views)?.let { "$it views" })
                    .joinToString("  ·  "),
                style = MaterialTheme.typography.bodySmall,
            )
            VerdictBlock(item, items)
            val total = if (durationMs > 0) durationMs else ((item.duration ?: 0.0) * 1000).toLong()
            Slider(
                value = if (total > 0) (positionMs.toFloat() / total).coerceIn(0f, 1f) else 0f,
                onValueChange = { f -> controller?.seekTo((f * total).toLong()); positionMs = (f * total).toLong() },
            )
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                Text(formatClock(positionMs / 1000.0))
                Text(formatClock(total / 1000.0))
            }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceEvenly, verticalAlignment = Alignment.CenterVertically) {
                OutlinedButton(onClick = { vm.previous() }) { Text("⏮") }
                OutlinedButton(onClick = { controller?.seekTo((positionMs - 15_000).coerceAtLeast(0)) }) { Text("-15 s") }
                Button(onClick = {
                    val c = controller ?: return@Button
                    if (c.currentMediaItem?.mediaId != item.id) vm.play(item) else if (c.isPlaying) c.pause() else c.play()
                }) { Text(if (playing) "Pause" else "Play", fontSize = 18.sp) }
                OutlinedButton(onClick = { controller?.seekTo(positionMs + 15_000) }) { Text("+15 s") }
                OutlinedButton(onClick = { vm.next() }) { Text("⏭") }
            }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceEvenly) {
                SPEEDS.forEach { s ->
                    TextButton(onClick = { controller?.setPlaybackSpeed(s); speed = s }) {
                        Text(if (s == speed) "[${s}x]" else "${s}x")
                    }
                }
            }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceEvenly) {
                Button(onClick = { vm.done(item) }) { Text("Done") }
                OutlinedButton(onClick = { vm.next() }) { Text("Next") }
                OutlinedButton(onClick = { confirmSkip = true }) { Text("Skip & don't come back") }
            }
            val summaryReady = item.summarized && item.summaryPath != null && File(item.summaryPath).exists()
            OutlinedButton(onClick = { vm.screen = Screen.Summary(item.id) }, enabled = summaryReady, modifier = Modifier.fillMaxWidth()) {
                Text(if (summaryReady) "Summary" else if (!item.summarized) "Summary: not written yet" else "Summary: not downloaded")
            }
            HorizontalDivider()
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceEvenly) {
                Button(onClick = { vm.feedbackFor = item.id }) { Text("Feedback · notes · 🎤") }
                if (isDisputable(item)) OutlinedButton(onClick = { vm.dispute(item) }) { Text("Disagree with ${item.verdict}") }
            }
            if (item.notes.isNotBlank()) Text("Notes: ${item.notes}", style = MaterialTheme.typography.bodySmall)
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SummaryScreen(vm: ListenViewModel, id: String) {
    val items by vm.items.collectAsStateWithLifecycle()
    val item = items.firstOrNull { it.id == id }
    Scaffold(topBar = {
        TopAppBar(
            title = { Text(item?.title ?: "Summary", maxLines = 1) },
            navigationIcon = { TextButton(onClick = { vm.screen = Screen.Player(id) }) { Text("←") } },
        )
    }) { pad ->
        val path = item?.summaryPath?.takeIf { item.summarized && File(it).exists() }
        if (path == null) {
            Text("No summary yet.", Modifier.padding(pad).padding(16.dp)); return@Scaffold
        }
        AndroidView(
            factory = { ctx ->
                WebView(ctx).apply {
                    webViewClient = WebViewClient()
                    settings.javaScriptEnabled = true
                    settings.allowFileAccess = true
                }
            },
            update = { it.loadUrl(File(path).toURI().toString()) },
            modifier = Modifier.padding(pad).fillMaxSize(),
        )
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SettingsScreen(vm: ListenViewModel) {
    var baseUrl by remember { mutableStateOf(vm.settings.baseUrl) }
    var device by remember { mutableStateOf(vm.settings.device) }
    Scaffold(topBar = {
        TopAppBar(
            title = { Text("Settings") },
            navigationIcon = { TextButton(onClick = { vm.screen = Screen.Queue }) { Text("←") } },
        )
    }) { pad ->
        Column(Modifier.padding(pad).padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            OutlinedTextField(baseUrl, { baseUrl = it }, label = { Text("Server base URL") }, modifier = Modifier.fillMaxWidth())
            OutlinedTextField(device, { device = it }, label = { Text("Device name") }, modifier = Modifier.fillMaxWidth())
            Button(onClick = {
                vm.settings.baseUrl = baseUrl
                vm.settings.device = device
                vm.toast = "Saved"
                vm.screen = Screen.Queue
            }) { Text("Save") }
        }
    }
}
