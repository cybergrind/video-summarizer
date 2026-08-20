package dev.vsum.listen.sync

import dev.vsum.listen.logic.UploadOutcome
import dev.vsum.listen.model.AudioAck
import dev.vsum.listen.model.AudioUpload
import dev.vsum.listen.model.Event
import dev.vsum.listen.model.RemoteEvent
import dev.vsum.listen.model.parseRemoteEvents
import dev.vsum.listen.model.Events
import dev.vsum.listen.model.ManifestItem
import dev.vsum.listen.model.parseManifest
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.File
import java.io.IOException

/** The only network code path (plan A1). Plain blocking OkHttp calls; callers run them off the main thread. */
class ServerApi(private val client: OkHttpClient, val baseUrl: String) {
    private val jsonType = "application/json; charset=utf-8".toMediaType()

    fun postEvents(events: List<Event>): List<String> {
        val req = Request.Builder().url("$baseUrl/api/feedback/events").post(Events.encode(events).toRequestBody(jsonType)).build()
        client.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) throw IOException("POST events: HTTP ${resp.code}")
            return Events.parseAccepted(resp.body!!.string())
        }
    }

    /** Events the server holds (optionally one video); only the types the app displays are kept. */
    fun events(video: String? = null): List<RemoteEvent> {
        val url = if (video == null) "$baseUrl/api/feedback/events" else "$baseUrl/api/feedback/events?video=$video"
        client.newCall(Request.Builder().url(url).build()).execute().use { resp ->
            if (!resp.isSuccessful) throw IOException("GET events: HTTP ${resp.code}")
            return parseRemoteEvents(resp.body!!.string())
        }
    }

    /**
     * `POST /api/feedback/audio` multipart for one voice note. Never throws: I/O errors become [UploadOutcome.Failed]
     * and the caller's state machine ([dev.vsum.listen.logic.afterUpload]) decides whether to retry.
     */
    fun postAudio(upload: AudioUpload, file: File): UploadOutcome {
        val body = MultipartBody.Builder().setType(MultipartBody.FORM)
            .apply { upload.video?.let { addFormDataPart("video", it) } }   // an audio ask may not be tied to an item
            .addFormDataPart("kind", upload.kind)
            .addFormDataPart("device", upload.device)
            .addFormDataPart("position_s", upload.positionS.toString())
            .addFormDataPart("ts", upload.ts)
            .addFormDataPart("id", upload.id)
            .addFormDataPart("audio", "${upload.id}.m4a", file.asRequestBody("audio/mp4".toMediaType()))
            .build()
        val req = Request.Builder().url("$baseUrl/api/feedback/audio").post(body).build()
        return try {
            client.newCall(req).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                if (resp.isSuccessful) UploadOutcome.Accepted(AudioAck.parse(text))
                else UploadOutcome.Refused(resp.code, text.take(200))
            }
        } catch (e: Exception) {
            UploadOutcome.Failed(e.message ?: e.javaClass.simpleName)
        }
    }

    fun manifest(device: String): List<ManifestItem> {
        val req = Request.Builder().url("$baseUrl/api/manifest?device=$device").build()
        client.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) throw IOException("GET manifest: HTTP ${resp.code}")
            return parseManifest(resp.body!!.string())
        }
    }

    /**
     * Download [url] into [dest], resuming from `<dest>.part` with a Range request if it exists.
     * Any failure leaves the .part file in place for the next sync.
     */
    fun download(url: String, dest: File) {
        dest.parentFile?.mkdirs()
        val part = File(dest.path + ".part")
        val have = if (part.exists()) part.length() else 0L
        val builder = Request.Builder().url(if (url.startsWith("http")) url else baseUrl + url)
        if (have > 0) builder.header("Range", "bytes=$have-")
        client.newCall(builder.build()).execute().use { resp ->
            if (!resp.isSuccessful) throw IOException("GET $url: HTTP ${resp.code}")
            val append = resp.code == 206 && have > 0
            if (!append && part.exists()) part.delete()
            resp.body!!.byteStream().use { input ->
                java.io.FileOutputStream(part, append).use { out -> input.copyTo(out) }
            }
        }
        if (dest.exists()) dest.delete()
        if (!part.renameTo(dest)) throw IOException("rename failed: $dest")
    }
}
