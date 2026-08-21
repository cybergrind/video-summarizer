# vsum listen — Android MVP (plan P3)

Offline-first queue player for the agent runs served by `vsum-web`. Syncs over the LAN on demand,
plays in the background (Media3 `MediaSessionService`, lock-screen controls), remembers positions,
and queues `progress` / `finished` / `skip` / `rating` / `note` / `tag` / `ask` / `dispute` events plus recorded
voice notes (`.m4a`) that reach `out/feedback/events.jsonl` / `out/feedback/audio/` on the next sync. Auto-skips ad
segments (SponsorBlock / LLM marks from the manifest) while playing.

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
./gradlew :app:testDebugUnitTest     # 166 JVM tests (manifest parsing, events, queue/playlist/resume, playback decisions, sort modes + added-at, sort scroll reset, skip events, age label + published_at, retirement fold + prune,
                                     #  sync with MockWebServer, feedback events/tags/dispute, voice-note upload state machine + multipart, ask status /
                                     #  read-back / reopen, explainability parse/merge/evidence, rating debounce, pause/resume around recording, audio asks,
                                     #  ad segments: parse/persist/merge + SkipPolicy + caption)
./gradlew :app:assembleDebug         # app/build/outputs/apk/debug/app-debug.apk
./gradlew :app:installDebug          # onto the attached phone
```

## Configure and run

Settings screen (gear icon): server base URL (default `http://video.lan`) and device name
(default: the phone model). For scripted runs the activity also accepts intent extras:

```bash
adb shell am start -n dev.vsum.listen/.MainActivity --es base_url http://video.lan --es device pixel --ez sync true
adb shell am start -n dev.vsum.listen/.MainActivity --es play 5j9cDZtLJrE   # start playback of an item (debug; a second call for the playing item logs "already playing, navigate only")
adb shell am start -n dev.vsum.listen/.MainActivity --ez pause true         # pause (debug)
adb shell am start -n dev.vsum.listen/.MainActivity --es open <id>        # = queue row tap: opens the card, never plays
adb shell am start -n dev.vsum.listen/.MainActivity --es toggle <id>      # = that card's Play/Pause button
adb shell am start -n dev.vsum.listen/.MainActivity --es fake_segments zeJA_W2VsB0:10-40   # inject a local sponsor segment (debug; until the next sync)
adb shell am start -n dev.vsum.listen/.MainActivity --es seek 8                          # seek the controller (seconds, debug)
adb logcat -s vsum.Sync vsum.Playback vsum.Skip
```

Verified on a Pixel 9 Pro (2026-08-20): sync of 5 items, `downloaded` events in `out/feedback/events.jsonl`,
background playback with the screen locked, position restored after `am force-stop`.
Screenshots live in `docs/` (kept out of git — they show a real personal queue).
Room schema is at version 10 (v4 adds `skipped`, `summarized`, `verdict`, `rankerPriority`, `reason`, `assessReason`; v5 adds
`items.tags` / `items.disputed`, rebuilds `events` with a nullable `video` and `positionS` / `tag` / `verdict` / `ask` columns, and
adds the `audio_uploads` and `remote_events` tables; v6 adds `items.reasonTags` / `assessTags` / `overlaps` / `links`, each a JSON
array of strings, default `[]`; v7 rebuilds `audio_uploads` with a nullable `video` and a `kind` column, default `'note'`; v8 adds `remote_events.device`;
v9 adds `items.segments`, a JSON array of segment objects, default `[]`; v10 adds `items.publishedAt`, the manifest's `published_at`
ISO instant, nullable — `logic/Age.kt` and the AGE sort prefer it over the day-only `published`, which anchored ages at 00:00 UTC).
All migrations are hand-written SQL in `data/Db.kt`.

Permissions: `INTERNET`, foreground-service / notification ones for playback, and `RECORD_AUDIO`. The mic permission is
requested from `MainActivity` (a `registerForActivityResult` launcher; a launcher created inside the bottom sheet's
dialog window never produced the system dialog on a Pixel 9 Pro). Until it is granted the hold-to-record control is a
plain **allow mic** button (`logic/Mic.kt`: ASK / ASK_AGAIN → system dialog, BLOCKED after "don't ask again" → the
app's Settings page); once granted it becomes the hold gesture. Debug: `--ez mic true` triggers the same request path,
`--es voice_test <video id>` records 1.5 s and queues the upload without touching the screen; `--ez voice_ask true` does the same as an
audio ask (`kind=ask`, no video).

## What works

- **Queue**: title · channel · published date · duration · progress bar · downloaded/done state · views meter
  (compact count "64k"/"1.2M" + bar relative to the most-viewed item in the queue); header shows
  "N h M min unplayed", last sync time, pending event count; Sync button with per-step progress.
  **Sort** bar: priority (default, the server's order) · rating (highest first, unrated last) · age (newest first,
  unknown date last) · added (server queue time, newest first: `Item.addedAt` = the manifest's `added_at`, the curator
  run's start; a server without it falls back to the first sync that delivered the id; Room v11, rows without a time sort last); tapping the active mode reverses it
  (unranked/unrated/undated stay last). The choice is persisted (`Settings.queueSort`) and drives the list, the
  playlist and the Continue card alike (`logic/Sort.kt`). The list keeps its scroll position across player/settings
  visits and sync refreshes (`LazyListState` lives in the view model); a sort change scrolls to the new top once the
  re-ordered list has composed (`SortScrollReset`).
  System back / back gesture goes one screen up (summary → player → queue); only the queue screen leaves the app.
  **Pull down to refresh** on the queue and Asks lists runs the same action as the Sync button (events up, manifest / ask
  read-back down; `logic/PullRefresh.kt`, Material3 `PullToRefreshBox`): the indicator spins while a sync is in flight, a
  pull during a running sync is ignored, the Sync button stays.
- **Sync** (exactly the SYNC table of `guides/listen-queue-plan.html`): queue one `progress` event per
  changed item → POST outbox (`/api/feedback/events`, synced on accepted ids) → GET `/api/manifest` →
  download missing `audio.mp3` (HTTP Range resume via `.part` files), `transcript.json`, `summary.html`
  into app-private storage → prune local files only for retired items. **Retirement is a fold over events by
  timestamp** (`logic/Retire.kt: retiredIds`): per video the latest of `finished | skip | dispute` wins, and only an
  accepted finished/skip retires — a later `dispute` (local, still unsent, or read back from another device)
  un-retires the item so it is never pruned, a later skip retires it again.
  Any step failure: toast, state kept. 1 GB audio cap. Everything renders from Room; offline is fine.
- **Playback decisions** (`logic/Playback.kt`): nothing in `Screens.kt` decides anything about playback; the UI names an
  intent on the ViewModel and the pure functions decide from the *screen's* item id vs the controller's `PlayerState`
  (loaded id / `playWhenReady` / position). `open(item)` = queue row tap: `Screen.Player(item.id)`, never plays.
  `toggleForItem(item)` = that card's button (`playerAction`): this item **playing → Pause**; this item **paused → Resume**
  in place (seek to the saved position only if the player sits at 0); **anything else → StartAt** the saved position with
  a fresh playlist, replacing whatever plays. `play(item)` = Continue card / now-playing bar title / `--es play`
  (`playAction`): same, except the item already playing is **NavigateOnly** (never restarted: it used to rewind to the
  up-to-5-s-old saved position). `toggleNowPlaying()` = the bar's button, whatever is loaded. `buttonLabel` says "Pause"
  only for the item that plays; `followTransition` moves a card to the next item only when *its* item advanced
  (auto-advance, Next, notification) — a card opened on another item stays put (bug: while A played, row B opened A).
  Logcat: `vsum.Sync: open <id>: card only` / `play <id> from Ns` / `play <id>: paused` / `play <id>: resumed in place` /
  `play <id>: already playing, navigate only`.
- **Now-playing bar** on the queue, under the header: "Now playing / Paused · title" with a **Play/Pause** button, shown
  whenever the controller has a media item. Tapping the title opens the player (NavigateOnly). The button is
  `ListenViewModel.togglePlayPause`, the same `MediaController` call the player screen uses, and the playing state
  comes from `NowPlaying.playing` (a `Player.Listener.onIsPlayingChanged` mirror), so the bar, the player and the
  notification never disagree. Logcat: `vsum.Sync: toggle: pause` → `playWhenReady=false reason=1`.
- **Resume**: a **Continue** card at the top of the queue (▶ title · from mm:ss) for the last played unfinished
  item (id kept in SharedPreferences by the service), or **Play all** when nothing is in progress. Tapping it
  rebuilds the playlist (`logic/Queue.kt: playlistFor`) and seeks to the saved position — unless that item is already
  loaded in the player (see Play decision above). The position is saved
  every 5 s, on pause / headphone unplug, and synchronously in `onDestroy` (task swipe, service stop); every save
  marks the row dirty so the next sync queues one `progress` event. After process death the notification or a
  headset button rebuilds the same playlist through `MediaSession.Callback.onPlaybackResumption`
  (+ `MediaButtonReceiver` in the manifest).
- **Skip / queue**: every row has a ⊘ toggle (↺ to un-skip). Skipped rows are dimmed, excluded from the playlist,
  persisted (`Item.skipped`) and queue one `skip` event; the row stays visible until the server accepts the event
  and the next sync prunes it. Un-skip is local only. Rows show a caption with the curator verdict and reason
  ("boost · …"), the curator/ranker **tags as chips** and an **evidence** list (see Explainability) and a "no summary yet" marker for unsummarized items; `verdict == "skip"` pre-marks a row (can be
  un-skipped, and a repeated verdict does not re-skip it). A re-sync reorders the list and swaps the upcoming part
  of the live playlist (`replaceMediaItems`) without touching the item that is playing.
- **Player**: ⏮ / -15 s / Play-Pause / +15 s / ⏭, speed 1.0–2.0×, seek bar, age ("3d ago") in the header,
  **Done**, **Next** (just moves on), **Skip & don't come back** (confirm dialog → skipped + `skip` event),
  **Summary** button (WebView of the downloaded summary.html; disabled when not summarized / not downloaded),
  rating slider 1–10 (one `rating` event per interaction: steps are debounced ~700 ms after the slider rests, or flushed
  when the sheet closes — `logic/Rating.kt: RatingDebouncer`), text note. Background playback + notification/lock-screen controls come from Media3;
  auto-advance through the non-skipped queue; `finished` at ≥ 95 % or at item end or on Done.
- **Manifest contract**: tolerates old and new payloads. New optional fields `summarized` (default true),
  `verdict`, `priority`, `ranker_priority`, `reason`, `assess_reason`, and the explainability lists `reason_tags`,
  `assess_tags`, `overlaps`, `links` (absent or `null` = empty). For unsummarized items `transcript_url` /
  `summary_url` may 404: audio is mandatory, text files are fetched opportunistically and retried on every sync.

- **Ad auto-skip** (user ask: "automatically mark ads inside videos"): every manifest item may carry
  `segments: [{start_s, end_s, category, source, confidence, label}]` (`category` ∈ sponsor · selfpromo · interaction ·
  intro · outro · preview · filler, `source` ∈ sponsorblock · llm; sorted, non-overlapping; absent / `null` = none, so old
  servers keep working). They are persisted as JSON (`Item.segments`, Room v9, `model/Segment.kt: segmentsJson / segmentsFrom`)
  and replaced on every sync (server wins). `PlaybackService` runs a 500 ms ticker while playing and asks the pure
  `logic/SkipPolicy.kt: skipDecision(position, segments, enabledCategories, alreadySkipped)` → `Skip(toS, segment)` | `None`
  (inside = `start <= pos < end`); on a skip it `seekTo(end)`s, toasts "Skipped sponsor (30 s)", logs `vsum.Skip: skipped sponsor
  10.0-40.0` and saves the position (dirty → the usual `progress` event on the next sync). `SkipTracker` wraps the rule with the
  per-playback state: a segment is **never skipped twice in one playback** (seeking back into it is deliberate) and any seek
  within **2 s after a skip** is honoured (no re-skip of another segment either); the set resets on every media-item
  transition. Defaults: on, categories sponsor + selfpromo + interaction (`Settings.skipAds` / `skipCategories`, the service
  reads the prefs on every tick). UI: coloured spans under the player's seek bar (one colour per category, faded when the
  category is off), an "N ads" caption in the queue row (enabled categories only), and in Settings a **Skip ads** switch plus
  one chip per category. Debug: `--es fake_segments <id>:<start>-<end>[,<start>-<end>]` writes sponsor segments into the
  local row (the next sync overwrites them), `--es seek <s>` seeks the controller.
  Verified on the Pixel 9 Pro (2026-08-21): `fake_segments zeJA_W2VsB0:10-40` → `play` → `seek 8` → `vsum.Skip: skipped sponsor
  10.0-40.0` once; a following `seek 20` back into the segment was left alone.
- **Feedback sheet** (W2-android of `guides/discovery-design.html` §7): long-press a queue row or tap its ⋯ button,
  or press **Feedback · notes · 🎤** in the player. It holds the rating slider, the five tag chips (`clickbait`,
  `too-basic`, `already-knew`, `great-author`, `more-like-this`; switching one on queues a `tag` event, switching it
  off is local — the chips show the latest state and are kept in `Item.tags`), a text note that carries the current
  playback position (`note {text, position_s}`; `position_s` = controller position when the item is playing, else the
  saved one), a **hold-to-record** mic (MediaRecorder, AAC/MPEG-4 mono 16 kHz → `files/voice/<uuid>.m4a`; clips
  under 0.5 s are dropped; without the permission the button asks for it, see Permissions). **Recording silences
  playback**: the hold pauses the player if it is playing and resumes it when the hold ends (clip, dropped, failed
  start or sheet dismissed) — unless the user touched playback meanwhile (play from the notification, or play then pause):
  their last choice stands (`logic/RecordingPlayback.kt: RecordingPlaybackPolicy`, fed by a `Player.Listener` in the view
  model; `--es voice_test` goes through the same path). The clip's `position_s` is the position at the *start* of the hold,
  read before the pause. The recorder also takes transient exclusive audio focus while the mic is open, so other apps
  stop too. Logcat: `vsum.Sync: recording: paused playback` → `vsum.Voice: recording` … `stopped` → `vsum.Sync: recording
  ended: resumed playback`. The list of this item's voice notes with their state (queued → transcribing… →
  transcript / failed / rejected) and a **Correct** action that copies a transcript into the note field (a correction
  is a new `note`), and an **Ask about this video** field (`ask {text, video}`).
- **Voice-note uploads**: an `audio_uploads` row per clip (client uuid = event id, so retries are idempotent), sent as
  multipart `POST /api/feedback/audio` on every sync after the event outbox: 2xx → `uploaded` (local file deleted),
  4xx (413 too big, 415 bad type, 422) → `rejected` for good, I/O errors / 5xx / 429 → stays `pending`, attempt count
  and last error kept. The form carries `kind` = `note` (default) | `ask` (`AudioUpload.kind`); for an `ask` the `video` part
  is omitted when the clip is not tied to an item. After uploads (or whenever an ask / voice note exists) the sync reads `GET /api/feedback/events`
  once and stores `audio_note` / `ask_done` / `ask_reopen` rows in `remote_events`; opening a sheet with a voice note
  still waiting for its transcript triggers one more read for that video. No continuous polling.
- **Explainability** (design §1 "Explainable"): every item carries the ranker's `reason_tags`, the curator's
  `assess_tags`, the `overlaps` (vault links `[[videos/<id>]]` of consumed videos it duplicates) and the ranker's
  evidence `links`. They are persisted (Room v6), replaced on every sync (server wins) and rendered by one
  `VerdictBlock` in the queue row (compact: max 3 evidence lines), the player and the feedback sheet: tags as small
  chips (curator first, then ranker, de-duplicated), evidence as "↔ overlaps: <title>" / "→ <link>" lines where a
  `videos/<id>` resolves to the local title when the id is in the queue, else the link alias / text
  (`logic/Evidence.kt`). The dispute editor in the sheet names the overlaps the dispute argues against.
- **Ask**: **Ask** in the top bar → dialog → `ask {text}` with no video, or **hold to ask** (the same hold-to-record control
  as the sheet, also next to "Ask about this video" in the sheet where it carries the video): the clip is queued as an
  upload with `kind=ask`; the server transcribes it and appends an `ask` event whose `id` is the upload's client uuid, with
  `text` = transcript, `audio_path`, `lang`. **Audio asks** (`logic/Asks.kt: askRows(events, remote, uploads)`) appear in the
  Asks screen at once as "🎤 queued for upload" → "🎤 transcribing…" → the transcript (the `ask` event is read back from
  `GET /api/feedback/events` on every sync and once when the Asks screen opens), or "rejected: …"; open/done works as for
  typed asks since `ask_done.ask` equals the upload uuid. The server keeps the client `id`; a `device` + `ts` match (`remoteAskFor`)
  is only a fallback for events that predate it. **Asks** screen lists the asks sent from this
  device, newest first, with open/done (latest `ask_done` / `ask_reopen` by `ts` wins, local reopens included) and
  "not sent yet" until synced. **Read-back rule**: every sync reads `GET /api/feedback/events` whenever any ask from
  this device is not yet known as done (including one flushed in the same sync), so an ask-only device still sees
  `ask_done`. Done asks have a **Reopen** action that queues `ask_reopen {ask: <original id>}`.
- **Dispute**: rows whose verdict is `skip` or `demote` show **Disagree** next to the caption (also in the player and,
  with an optional reason, in the sheet) → `dispute {verdict, text?}`; the row is un-skipped locally and marked
  "disputed" (one dispute per verdict; the server un-retires the video, and so does the local retirement fold — the
  row is never pruned while the dispute is the latest event).
- **Offline**: events and uploads live in Room and flush on the next sync; the header shows
  "N events pending · M voice notes pending".

## Not in this MVP (plan P4)

Transcript-follow view, per-device prune.
