package dev.vsum.listen

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.provider.Settings
import android.util.Log
import android.os.Build
import android.os.Bundle
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.LaunchedEffect
import dev.vsum.listen.ui.ListenUi
import dev.vsum.listen.ui.ListenViewModel
import dev.vsum.listen.player.RecordResult
import dev.vsum.listen.player.VoiceRecorder
import dev.vsum.listen.model.UploadKind
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import androidx.lifecycle.lifecycleScope

class MainActivity : ComponentActivity() {
    private val vm: ListenViewModel by viewModels()
    private val askNotifications = registerForActivityResult(ActivityResultContracts.RequestPermission()) {}
    /** RECORD_AUDIO must be requested from the Activity (a launcher created inside the bottom sheet's dialog window never showed the system dialog). */
    private val askMic = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        vm.onMicResult(granted, shouldShowRequestPermissionRationale(Manifest.permission.RECORD_AUDIO))
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        vm.requestMicPermission = { Log.i(ListenViewModel.TAG, "requesting RECORD_AUDIO"); askMic.launch(Manifest.permission.RECORD_AUDIO) }
        vm.openAppSettings = {
            startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", packageName, null)))
        }
        vm.refreshMic(micGranted())
        applyIntentExtras(intent)
        if (Build.VERSION.SDK_INT >= 33) askNotifications.launch(Manifest.permission.POST_NOTIFICATIONS)
        setContent {
            MaterialTheme {
                LaunchedEffect(vm.toast) {
                    vm.toast?.let { Toast.makeText(this@MainActivity, it, Toast.LENGTH_LONG).show(); vm.toast = null }
                }
                ListenUi(vm)
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        applyIntentExtras(intent)
    }

    private fun micGranted() = checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED

    /**
     * Debug hooks: `adb shell am start -n dev.vsum.listen/.MainActivity --es base_url http://host:8102 --ez sync true --es play <id> --ez pause true
     * --ez mic true` (same path as the mic button: system dialog or Settings) ` --es voice_test <video id>` (record 1.5 s through
     * VoiceRecorder and queue the upload, to verify the mic end to end without touching the screen) ` --ez voice_ask true` (same,
     * but queued as an audio ask with no video: multipart kind=ask) ` --es fake_segments <id>:10-40` (inject a sponsor segment
     * locally, to verify auto-skip before the server serves any) ` --es seek 8` (seek the controller, seconds) ` --es open <id>` (the queue row tap:
     * card only, no playback) ` --es toggle <id>` (that card's Play/Pause button) ` --es mark_ad <id>` (the card's "Mark ad": `ad_mark` at the current position).
     */
    private fun applyIntentExtras(intent: Intent?) {
        intent?.getStringExtra("base_url")?.let { vm.settings.baseUrl = it }
        intent?.getStringExtra("device")?.let { vm.settings.device = it }
        if (intent?.getBooleanExtra("sync", false) == true) vm.sync()
        intent?.getStringExtra("play")?.let { vm.playById(it); intent.removeExtra("play") }  // consumed: activity recreation must not restart playback
        intent?.getStringExtra("open")?.let { id -> vm.items.value.firstOrNull { it.id == id }?.let(vm::open); intent.removeExtra("open") }  // = queue row tap
        intent?.getStringExtra("toggle")?.let { id -> vm.items.value.firstOrNull { it.id == id }?.let(vm::toggleForItem); intent.removeExtra("toggle") }  // = card button
        if (intent?.getBooleanExtra("pause", false) == true) vm.controller?.pause()
        intent?.getStringExtra("fake_segments")?.let { vm.fakeSegments(it); intent.removeExtra("fake_segments") }
        intent?.getStringExtra("seek")?.toDoubleOrNull()?.let { vm.seekTo(it); intent.removeExtra("seek") }
        intent?.getStringExtra("mark_ad")?.let { id -> vm.items.value.firstOrNull { it.id == id }?.let(vm::markAd); intent.removeExtra("mark_ad") }  // = the card's "Mark ad" button
        if (intent?.getBooleanExtra("mic", false) == true) { intent.removeExtra("mic"); vm.micPressed() }
        val voiceAsk = intent?.getBooleanExtra("voice_ask", false) == true
        (intent?.getStringExtra("voice_test") ?: if (voiceAsk) "" else null)?.let { video ->
            intent?.removeExtra("voice_test"); intent?.removeExtra("voice_ask")
            val kind = if (voiceAsk) UploadKind.ASK else UploadKind.NOTE
            lifecycleScope.launch {
                val rec = VoiceRecorder(this@MainActivity)
                val item = vm.items.value.firstOrNull { it.id == video }
                val positionS = item?.let { vm.positionOf(it) } ?: 0.0   // before the pause: position at record start
                vm.recordingStarted()
                val error = if (micGranted()) rec.start() else "RECORD_AUDIO not granted"
                delay(1500)
                val result = if (error == null) rec.stop() else RecordResult.Dropped(error)
                vm.recordingEnded()
                val file = (result as? RecordResult.Clip)?.file
                Log.i(VoiceRecorder.TAG, "voice_test($kind): result=$result bytes=${file?.length()}")
                if (result is RecordResult.Dropped) vm.toast = "recording failed: ${result.why}"
                if (file != null && (item != null || voiceAsk)) vm.addVoiceNote(item, file, positionS, kind)
            }
        }
    }

    override fun onStart() {
        super.onStart()
        vm.connectController()
        vm.refreshMic(micGranted())
    }
}
