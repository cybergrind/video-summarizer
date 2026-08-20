# vsum listen — Android MVP (plan P3)

Offline-first queue player for the agent runs served by `vsum-web`. Syncs over the LAN on demand,
plays in the background (Media3 `MediaSessionService`, lock-screen controls), remembers positions,
and queues `progress` / `finished` / `skip` / `rating` / `note` events that reach
`out/feedback/events.jsonl` on the next sync.

## Versions (pinned)

| Thing            | Version                                   |
|------------------|-------------------------------------------|
| Gradle (wrapper) | 8.13                                      |
| AGP              | 8.11.1                                    |
| Kotlin / KSP     | 2.1.21 / 2.1.21-2.0.2                     |
| compileSdk / target / min | 36 / 36 / 26                     |
| Compose BOM      | 2025.06.01 (Material 3)                   |
| Media3           | 1.7.1 (exoplayer + session)               |
| Room             | 2.7.2                                     |
| OkHttp           | 4.12.0 (+ mockwebserver in tests)         |
| kotlinx.serialization | 1.8.1                                |
| JDK              | Android Studio JBR 21 (`/opt/android-studio/jbr`) |

## Build / test / install

```bash
cd android
echo "sdk.dir=$HOME/Android/Sdk" > local.properties        # not committed
export JAVA_HOME=/opt/android-studio/jbr
./gradlew :app:testDebugUnitTest     # 56 JVM tests (manifest parsing, events, queue/playlist/resume, skip events, age label, prune rule, sync with MockWebServer)
./gradlew :app:assembleDebug         # app/build/outputs/apk/debug/app-debug.apk
./gradlew :app:installDebug          # onto the attached phone
```

## Configure and run

Settings screen (gear icon): server base URL (default `http://video.lan`) and device name
(default: the phone model). For scripted runs the activity also accepts intent extras:

```bash
adb shell am start -n dev.vsum.listen/.MainActivity --es base_url http://video.lan --es device pixel --ez sync true
adb shell am start -n dev.vsum.listen/.MainActivity --es play 5j9cDZtLJrE   # start playback of an item (debug)
adb shell am start -n dev.vsum.listen/.MainActivity --ez pause true         # pause (debug)
adb logcat -s vsum.Sync vsum.Playback
```

Verified on a Pixel 9 Pro (2026-08-20): sync of 5 items, `downloaded` events in `out/feedback/events.jsonl`,
background playback with the screen locked, position restored after `am force-stop`.
Screenshots live in `docs/` (kept out of git — they show a real personal queue).
Room schema is at version 4 (v4 adds `skipped`, `summarized`, `verdict`, `rankerPriority`, `reason`, `assessReason`).

## What works

- **Queue**: title · channel · published date · duration · progress bar · downloaded/done state · views meter
  (compact count "64k"/"1.2M" + bar relative to the most-viewed item in the queue); header shows
  "N h M min unplayed", last sync time, pending event count; Sync button with per-step progress.
- **Sync** (exactly the SYNC table of `guides/listen-queue-plan.html`): queue one `progress` event per
  changed item → POST outbox (`/api/feedback/events`, synced on accepted ids) → GET `/api/manifest` →
  download missing `audio.mp3` (HTTP Range resume via `.part` files), `transcript.json`, `summary.html`
  into app-private storage → prune local files only for items whose finished/skip event was accepted.
  Any step failure: toast, state kept. 1 GB audio cap. Everything renders from Room; offline is fine.
- **Resume**: a **Continue** card at the top of the queue (▶ title · from mm:ss) for the last played unfinished
  item (id kept in SharedPreferences by the service), or **Play all** when nothing is in progress. Tapping it
  rebuilds the playlist (`logic/Queue.kt: playlistFor`) and seeks to the saved position. The position is saved
  every 5 s, on pause / headphone unplug, and synchronously in `onDestroy` (task swipe, service stop); every save
  marks the row dirty so the next sync queues one `progress` event. After process death the notification or a
  headset button rebuilds the same playlist through `MediaSession.Callback.onPlaybackResumption`
  (+ `MediaButtonReceiver` in the manifest).
- **Skip / queue**: every row has a ⊘ toggle (↺ to un-skip). Skipped rows are dimmed, excluded from the playlist,
  persisted (`Item.skipped`) and queue one `skip` event; the row stays visible until the server accepts the event
  and the next sync prunes it. Un-skip is local only. Rows show a caption with the curator verdict and reason
  ("boost · …") and a "no summary yet" marker for unsummarized items; `verdict == "skip"` pre-marks a row (can be
  un-skipped, and a repeated verdict does not re-skip it). A re-sync reorders the list and swaps the upcoming part
  of the live playlist (`replaceMediaItems`) without touching the item that is playing.
- **Player**: ⏮ / -15 s / Play-Pause / +15 s / ⏭, speed 1.0–2.0×, seek bar, age ("3d ago") in the header,
  **Done**, **Next** (just moves on), **Skip & don't come back** (confirm dialog → skipped + `skip` event),
  **Summary** button (WebView of the downloaded summary.html; disabled when not summarized / not downloaded),
  rating slider 1–10, text note. Background playback + notification/lock-screen controls come from Media3;
  auto-advance through the non-skipped queue; `finished` at ≥ 95 % or at item end or on Done.
- **Manifest contract**: tolerates old and new payloads. New optional fields `summarized` (default true),
  `verdict`, `priority`, `ranker_priority`, `reason`, `assess_reason`. For unsummarized items `transcript_url` /
  `summary_url` may 404: audio is mandatory, text files are fetched opportunistically and retried on every sync.

## Not in this MVP (plan P4)

Transcript-follow view, voice notes, per-device prune.
