package dev.vsum.listen

import android.Manifest
import android.content.Intent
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

class MainActivity : ComponentActivity() {
    private val vm: ListenViewModel by viewModels()
    private val askNotifications = registerForActivityResult(ActivityResultContracts.RequestPermission()) {}

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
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

    /** Debug hooks: `adb shell am start -n dev.vsum.listen/.MainActivity --es base_url http://host:8102 --ez sync true --es play <id> --ez pause true`. */
    private fun applyIntentExtras(intent: Intent?) {
        intent?.getStringExtra("base_url")?.let { vm.settings.baseUrl = it }
        intent?.getStringExtra("device")?.let { vm.settings.device = it }
        if (intent?.getBooleanExtra("sync", false) == true) vm.sync()
        intent?.getStringExtra("play")?.let { vm.playById(it); intent.removeExtra("play") }  // consumed: activity recreation must not restart playback
        if (intent?.getBooleanExtra("pause", false) == true) vm.controller?.pause()
    }

    override fun onStart() {
        super.onStart()
        vm.connectController()
    }
}
