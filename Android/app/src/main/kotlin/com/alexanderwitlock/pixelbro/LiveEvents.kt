package com.alexanderwitlock.pixelbro

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject

/**
 * The server's WebSocket (/ws): chat messages, streamed replies, job progress, gallery and task updates, telemetry.
 * Reconnects by itself, signing back in with the device key when needed.
 */
class LiveEvents(private val api: Api, private val scope: CoroutineScope) {
    @Volatile private var socket: WebSocket? = null
    private var loop: Job? = null
    var connected = false; private set
    /** (type, data) for every event; called on a background thread */
    var onEvent: ((String, Any?) -> Unit)? = null
    var onState: ((Boolean) -> Unit)? = null

    fun start() {
        if (loop?.isActive == true) return
        loop = scope.launch(Dispatchers.IO) { run() }
    }

    fun stop() {
        loop?.cancel(); loop = null
        socket?.close(1001, null); socket = null
        setConnected(false)
    }

    fun send(obj: JSONObject) { socket?.send(obj.toString()) }

    private fun setConnected(on: Boolean) {
        if (connected == on) return
        connected = on
        onState?.invoke(on)
    }

    private suspend fun run() {
        var backoff = 1L
        while (currentCoroutineContext().isActive) {
            // A cheap authenticated call first: it renews an expired session cookie before the handshake
            runCatching { api.exchange("/api/v1/session-context").close() }
            val closed = CompletableDeferred<Boolean>()  // true when anything arrived
            var gotAny = false
            val req = Request.Builder().url(api.webSocketUrl).header("User-Agent", api.userAgent)
                .apply { Identity.cookieHeader()?.let { header("Cookie", it) } }.build()
            socket = api.client.newWebSocket(req, object : WebSocketListener() {
                override fun onMessage(webSocket: WebSocket, text: String) {
                    gotAny = true
                    setConnected(true)
                    val o = runCatching { JSONObject(text) }.getOrNull() ?: return
                    onEvent?.invoke(o.optString("type"), if (o.isNull("data")) null else o.opt("data"))
                }
                override fun onOpen(webSocket: WebSocket, response: Response) { setConnected(true) }
                override fun onClosed(webSocket: WebSocket, code: Int, reason: String) { closed.complete(gotAny) }
                override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) { closed.complete(gotAny) }
            })
            val any = closed.await()
            socket = null
            setConnected(false)
            if (any) backoff = 1 else runCatching { api.refreshSession() }
            delay(backoff * 1000)
            backoff = (backoff * 2).coerceAtMost(30)
        }
    }
}
