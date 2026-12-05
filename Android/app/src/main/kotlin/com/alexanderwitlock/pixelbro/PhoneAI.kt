package com.alexanderwitlock.pixelbro

import android.content.Context
import com.google.mlkit.genai.common.DownloadStatus
import com.google.mlkit.genai.common.FeatureStatus
import com.google.mlkit.genai.common.StreamingCallback
import com.google.mlkit.genai.prompt.Generation
import com.google.mlkit.genai.prompt.GenerativeModel
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.UUID

/**
 * The phone's own on-device model: Gemini Nano through Android AICore (ML Kit GenAI Prompt API), on the phones
 * that have it (recent Pixels, Galaxy S and others). Used for chats that stay on the phone, for answers when PixelBro
 * can't be reached, and for chat jobs the server hands to the phone while the Mac and GPU helpers are busy.
 * On a phone without it, everything about the on-device model is hidden.
 */
class PhoneAI {
    companion object {
        const val NAME = "Gemini Nano"
        val PERSONA = """
            You are PixelBro, a witty, warm and genuinely helpful personal AI. You're running on the user's Android
            phone, so you can't make images, songs or videos, can't see their files, and don't know what's on their
            computer: say so briefly if asked. Answer clearly and keep it reasonably short.
        """.trimIndent().replace("\n", " ")
    }

    data class Turn(val role: String, val content: String)

    private val model: GenerativeModel? by lazy { runCatching { Generation.getClient() }.getOrNull() }
    @Volatile var status = -1; private set   // a FeatureStatus, or -1 before the first check
    @Volatile var downloading = false; private set
    var onChange: (() -> Unit)? = null

    val isAvailable get() = status == FeatureStatus.AVAILABLE
    /** Whether this phone can have an on-device model at all (now, or after a download) */
    val supported get() = status == FeatureStatus.AVAILABLE || status == FeatureStatus.DOWNLOADABLE || status == FeatureStatus.DOWNLOADING

    val statusText: String get() = when (status) {
        FeatureStatus.AVAILABLE -> "Ready ($NAME, on this phone)"
        FeatureStatus.DOWNLOADABLE -> "$NAME can be downloaded to this phone"
        FeatureStatus.DOWNLOADING -> "$NAME is downloading"
        -1 -> "Checking…"
        else -> "This phone has no on-device model"
    }

    fun statusDict(): JSONObject = JSONObject().put("available", isAvailable).put("supported", supported)
        .put("status", statusText).put("name", NAME).put("downloadable", status == FeatureStatus.DOWNLOADABLE && !downloading)

    /** Asks AICore whether Gemini Nano is here (phones without AICore come back unavailable). */
    suspend fun refresh(): Int {
        val m = model
        status = if (m == null) FeatureStatus.UNAVAILABLE else runCatching { m.checkStatus() }.getOrDefault(FeatureStatus.UNAVAILABLE)
        onChange?.invoke()
        return status
    }

    /** Downloads Gemini Nano through AICore (only when the person asks for it). */
    suspend fun download() {
        val m = model ?: return
        if (downloading) return
        downloading = true
        onChange?.invoke()
        try {
            m.download().collect { s -> if (s is DownloadStatus.DownloadCompleted || s is DownloadStatus.DownloadFailed) refresh() }
        } finally {
            downloading = false
            refresh()
        }
    }

    /** The conversation squeezed into one prompt (the on-device model has a small context window). */
    private fun prompt(system: String, history: List<Turn>, latest: String): String {
        val lines = ArrayDeque<String>()
        var budget = 6000
        for (t in history.asReversed()) {
            val line = "${if (t.role == "user") "User" else "PixelBro"}: ${t.content.take(800)}"
            budget -= line.length
            if (budget < 0) break
            lines.addFirst(line)
        }
        val context = if (lines.isEmpty()) "" else "Conversation so far:\n${lines.joinToString("\n")}\n\n"
        return "$system\n\n${context}User: $latest\nPixelBro:"
    }

    /** The reply; `onText` gets the whole text so far as it's written. */
    suspend fun reply(system: String, history: List<Turn>, latest: String, onText: ((String) -> Unit)? = null): String {
        val m = model ?: throw IllegalStateException("This phone has no on-device model")
        if (!isAvailable) throw IllegalStateException(statusText)
        val sb = StringBuilder()
        val res = m.generateContent(prompt(system.ifBlank { PERSONA }, history, latest), object : StreamingCallback {
            override fun onNewText(text: String) { sb.append(text); onText?.invoke(sb.toString()) }
        })
        return (res.candidates.firstOrNull()?.text ?: sb.toString()).trim()
    }
}

/** Chats that live only on this phone, answered by the on-device model. Nothing about them reaches the server. */
class LocalChats(ctx: Context) {
    private val file = File(ctx.filesDir, "local-chats.json")
    private var chats: JSONArray = runCatching { JSONArray(file.readText()) }.getOrDefault(JSONArray())

    private fun save() { file.writeText(sorted().toString()) }
    private fun sorted(): JSONArray = JSONArray((0 until chats.length()).map { chats.getJSONObject(it) }.sortedByDescending { it.optDouble("updated") })
    private fun find(id: String) = (0 until chats.length()).map { chats.getJSONObject(it) }.firstOrNull { it.optString("id") == id }
    private fun now() = System.currentTimeMillis() / 1000.0

    fun list(): JSONArray = sorted()

    fun create(): JSONObject {
        val c = JSONObject().put("id", "local-${UUID.randomUUID().toString().take(8)}").put("title", "On this phone")
            .put("messages", JSONArray()).put("updated", now())
        chats.put(c); save()
        return c
    }

    fun append(id: String, role: String, content: String) {
        val c = find(id) ?: return
        c.getJSONArray("messages").put(JSONObject().put("role", role).put("content", content).put("at", now()))
        c.put("updated", now())
        if (c.optString("title") == "On this phone" && role == "user") c.put("title", content.take(40))
        save()
    }

    fun delete(id: String) {
        chats = JSONArray((0 until chats.length()).map { chats.getJSONObject(it) }.filter { it.optString("id") != id })
        save()
    }
}
