package dev.vsum.listen.sync

import dev.vsum.listen.model.Event
import dev.vsum.listen.model.Events
import dev.vsum.listen.model.ManifestItem
import dev.vsum.listen.model.parseManifest
import okhttp3.MediaType.Companion.toMediaType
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
