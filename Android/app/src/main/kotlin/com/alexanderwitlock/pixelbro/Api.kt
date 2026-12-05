package com.alexanderwitlock.pixelbro

import android.content.Context
import android.os.Build
import okhttp3.CookieJar
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.TimeUnit

class ApiException(val status: Int, message: String) : Exception(message)

/**
 * Talks to the PixelBro server. Every call is blocking (callers run it off the main thread). The app keeps the
 * cookies itself instead of a cookie jar, and renews the short-lived session by signing a challenge with the device
 * key when the server says it expired, the same as the iPhone app.
 */
class Api(ctx: Context) {
    companion object {
        const val DEFAULT_REMOTE = "https://pixelbro.duckdns.org:6969"
    }

    private val prefs = ctx.getSharedPreferences("api", Context.MODE_PRIVATE)
    // The server binds each login to a device family by User-Agent: this says Android
    val userAgent = "PixelBro-Android/1.0 (Linux; Android ${Build.VERSION.RELEASE}; ${Build.MODEL})"
    private val refreshLock = Any()
    private var keyRejections = 0
    /** Called when the server rejects this device's signed login twice in a row (it was removed, or the key changed). */
    var onRevoked: (() -> Unit)? = null

    val client: OkHttpClient = OkHttpClient.Builder()
        .cookieJar(CookieJar.NO_COOKIES)
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(10, TimeUnit.MINUTES)
        .writeTimeout(10, TimeUnit.MINUTES)
        .pingInterval(25, TimeUnit.SECONDS)
        .build()

    var remoteBase: HttpUrl = (prefs.getString("remoteBase", null) ?: DEFAULT_REMOTE).toHttpUrl()
        set(v) { field = v; prefs.edit().putString("remoteBase", v.toString()).apply() }

    val webSocketUrl: String
        get() = remoteBase.newBuilder().encodedPath("/ws").build().toString().replaceFirst("https://", "wss://")

    /** `path` is already percent-encoded and may carry a query (it comes straight from the page). */
    fun url(path: String): HttpUrl = (remoteBase.toString().trimEnd('/') + (if (path.startsWith("/")) path else "/$path")).toHttpUrl()

    /** One request with session renewal. Doesn't throw on HTTP errors; the caller must close the response. */
    fun exchange(path: String, method: String = "GET", body: ByteArray? = null, contentType: String? = null,
                 headers: Map<String, String> = emptyMap(), allowRefresh: Boolean = true): Response {
        val b = Request.Builder().url(url(path)).header("User-Agent", userAgent)
        Identity.cookieHeader()?.let { b.header("Cookie", it) }
        headers.forEach { (k, v) -> b.header(k, v) }
        val reqBody = if (method == "GET" || method == "HEAD") null
            else (body ?: ByteArray(0)).toRequestBody(contentType?.toMediaTypeOrNull())
        b.method(method, reqBody)
        val resp = client.newCall(b.build()).execute()
        Identity.absorb(resp)
        if ((resp.code == 401 || resp.code == 403) && allowRefresh && Identity.isPaired && !path.startsWith("/api/v1/auth/")) {
            resp.close()
            refreshSession()
            return exchange(path, method, body, contentType, headers, allowRefresh = false)
        }
        return resp
    }

    /** A JSON call; throws ApiException with the server's `detail` on an HTTP error. */
    fun json(path: String, method: String = "GET", payload: JSONObject? = null, allowRefresh: Boolean = true): JSONObject {
        exchange(path, method, payload?.toString()?.toByteArray(), if (payload != null) "application/json" else null,
            allowRefresh = allowRefresh).use { r ->
            val text = r.body.string()
            if (r.code !in 200..299) {
                val detail = runCatching { JSONObject(text).optString("detail") }.getOrNull()?.takeIf { it.isNotEmpty() }
                throw ApiException(r.code, detail ?: "Error ${r.code}")
            }
            return if (text.isBlank()) JSONObject() else JSONObject(text)
        }
    }

    // ------------------------------------------------------------------ pairing and the device key

    fun pair(code: String, deviceName: String) {
        val res = json("/api/v1/auth/pair", "POST", JSONObject()
            .put("code", code.trim()).put("device_name", deviceName).put("public_key", Identity.publicKeySPKI()),
            allowRefresh = false)
        val id = res.optJSONObject("device")?.optString("device_id")?.takeIf { it.isNotEmpty() }
            ?: throw ApiException(0, "PixelBro didn't confirm the pairing.")
        Identity.deviceId = id
    }

    /** Signs a one-time challenge with the device key to get a fresh session cookie (they last only minutes). */
    fun refreshSession(): Boolean = synchronized(refreshLock) {
        val id = Identity.deviceId ?: return false
        return try {
            val nonce = json("/api/v1/auth/challenge", "POST", JSONObject().put("device_id", id), allowRefresh = false)
                .optString("nonce").takeIf { it.isNotEmpty() } ?: return false
            try {
                json("/api/v1/auth/key-login", "POST", JSONObject().put("device_id", id).put("nonce", nonce)
                    .put("signature", Identity.sign(nonce)), allowRefresh = false)
            } catch (e: ApiException) {
                if (e.status == 401) {
                    // A fresh nonce was just issued, so a 401 here means the server doesn't accept this key
                    keyRejections += 1
                    if (keyRejections >= 2) { keyRejections = 0; onRevoked?.invoke() }
                }
                return false
            }
            keyRejections = 0
            true
        } catch (_: IOException) { false } catch (_: ApiException) { false }
    }
}
