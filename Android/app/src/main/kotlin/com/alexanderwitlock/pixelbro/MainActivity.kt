package com.alexanderwitlock.pixelbro

import android.annotation.SuppressLint
import android.content.ClipData
import android.content.ClipDescription
import android.content.ClipboardManager
import android.content.Intent
import android.content.pm.ApplicationInfo
import android.content.res.Configuration
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PersistableBundle
import android.os.PowerManager
import android.util.Base64
import android.util.Log
import android.view.HapticFeedbackConstants
import android.view.View
import android.webkit.ConsoleMessage
import android.webkit.MimeTypeMap
import android.webkit.RenderProcessGoneDetail
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.biometric.BiometricManager
import androidx.biometric.BiometricPrompt
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.webkit.JavaScriptReplyProxy
import androidx.webkit.WebMessageCompat
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayInputStream
import java.io.File
import java.io.IOException
import java.util.UUID
import kotlin.coroutines.resume

/**
 * PixelBro for Android: a native shell around the same signed web bundle the iPhone app runs. The page is served
 * from https://app.pixelbro.local (never on the network: every request is answered here), /api and /static are
 * forwarded to the server with the device's own session, and native powers are offered through the same bridge
 * the iPhone shell has (window.webkit.messageHandlers.pb), so one bundle works in both apps.
 */

private const val FRESH_START_MS = 600_000L
class MainActivity : AppCompatActivity() {
    companion object {
        const val HOST = "app.pixelbro.local"
        const val ORIGIN = "https://$HOST"
        private const val TAG = "PixelBro"

        /** Injected at document start, own origin only. Gives the page the iPhone shell's bridge API, and sends
         *  same-origin requests with a body through the bridge (WebView never shows a request's body to the app). */
        private val SHIM = """
            (function(){
              if (window.__pbAndroid || !window.PBNative) return; window.__pbAndroid = true;
              var port = window.PBNative, seq = 0, waiting = {};
              port.onmessage = function(e){ var m = JSON.parse(e.data), w = waiting[m.id]; if (!w) return; delete waiting[m.id];
                if (m.ok) w.resolve(m.value); else w.reject(new Error(m.error || 'Failed')); };
              function post(method, args){ return new Promise(function(resolve, reject){ var id = ++seq; waiting[id] = {resolve: resolve, reject: reject};
                port.postMessage(JSON.stringify({id: id, method: method, args: args || {}})); }); }
              window.webkit = { messageHandlers: { pb: { postMessage: function(msg){ return post(msg.method, msg.args); } } } };
              function b64(buf){ var u = new Uint8Array(buf), s = '', CH = 0x8000; for (var i = 0; i < u.length; i += CH) s += String.fromCharCode.apply(null, u.subarray(i, i + CH)); return btoa(s); }
              function unb64(s){ var b = atob(s), u = new Uint8Array(b.length); for (var i = 0; i < b.length; i++) u[i] = b.charCodeAt(i); return u; }
              var orig = window.fetch.bind(window);
              window.fetch = async function(input, init){
                var req = new Request(input, init), u = new URL(req.url, location.href);
                if (u.origin !== location.origin || req.method === 'GET' || req.method === 'HEAD') return orig(input, init);
                var headers = {}; req.headers.forEach(function(v, k){ headers[k] = v; });
                var r = await post('http.fetch', { path: u.pathname + u.search, method: req.method, headers: headers, body: b64(await req.arrayBuffer()) });
                var empty = r.status === 204 || r.status === 205 || r.status === 304;
                return new Response(empty ? null : unb64(r.body || ''), { status: r.status, headers: r.headers || {} });
              };
              window.addEventListener('error', function(e){ post('shell.error', {message: String(e.message) + ' (' + String(e.filename || '').split('/').pop() + ':' + e.lineno + ')'}).catch(function(){}); });
            })();
        """.trimIndent()
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private val main = Handler(Looper.getMainLooper())
    private lateinit var api: Api
    private lateinit var store: WebAppStore
    private lateinit var events: LiveEvents
    private lateinit var updater: AppUpdater
    private val ai = PhoneAI()
    private lateinit var localChats: LocalChats
    // The phone helper (chat jobs from the server while the Mac and GPU helpers are busy; needs the on-device model)
    private var workerAccepted = false
    private var jobsDone = 0
    private var workerCurrent = ""
    private var resumedNow = false
    private lateinit var root: FrameLayout
    private lateinit var webView: WebView
    private val prefs by lazy { getSharedPreferences("shell", MODE_PRIVATE) }
    private val debuggable by lazy { applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE != 0 }

    private var paired = false
    private var pageLoaded = false
    private var signedOutReason: String? = null
    private var wasInBackground = false
    private var backgroundedAt = 0L   // away this long (FRESH_START_MS) counts as a fresh start: a downloaded version starts then
    private var lastCheck = 0L
    private var readyTimer: Runnable? = null
    private var chromeScheme = "dark"
    private var fileCallback: ValueCallback<Array<Uri>>? = null

    // Notifications: Android 13+ asks the user once; the answer resumes notify.request
    private var notifyPermission: kotlinx.coroutines.CompletableDeferred<Boolean>? = null
    private val askNotify = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        notifyPermission?.complete(granted); notifyPermission = null
    }
    private var pendingNotifyOpen: String? = null
    private var pendingNotifyMessage = 0L

    private val pickFiles = registerForActivityResult(ActivityResultContracts.GetMultipleContents()) { uris ->
        fileCallback?.onReceiveValue(uris.toTypedArray())
        fileCallback = null
    }
    // Photos and videos together: Android's photo picker (the file picker takes only one type)
    private val pickMedia = registerForActivityResult(ActivityResultContracts.PickMultipleVisualMedia(20)) { uris ->
        fileCallback?.onReceiveValue(uris.toTypedArray())
        fileCallback = null
    }

    // ------------------------------------------------------------------ setup

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Identity.init(this)
        api = Api(this)
        store = WebAppStore(this)
        events = LiveEvents(api, scope)
        updater = AppUpdater(this, api) { store.updateKey }
        localChats = LocalChats(this)
        ai.onChange = { emit("ai", ai.statusDict()); if (events.connected) events.send(workerHello()) }
        scope.launch { ai.refresh() }
        paired = Identity.isPaired
        WebView.setWebContentsDebuggingEnabled(debuggable)

        WindowCompat.setDecorFitsSystemWindows(window, false)
        root = FrameLayout(this).apply { setBackgroundColor(Color.parseColor("#0B0B1A")) }
        webView = WebView(this).apply {
            setBackgroundColor(Color.TRANSPARENT)
            overScrollMode = View.OVER_SCROLL_NEVER
            isVerticalScrollBarEnabled = false
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.mediaPlaybackRequiresUserGesture = false
            settings.allowFileAccess = false
            settings.allowContentAccess = false
            settings.setSupportMultipleWindows(false)
            settings.userAgentString = settings.userAgentString + " PixelBroApp/Android"
        }
        root.addView(webView, FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT))
        setContentView(root)
        // The page sits between the status bar and the navigation bar, and shrinks above the keyboard
        ViewCompat.setOnApplyWindowInsetsListener(root) { v, insets ->
            val b = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.ime() or WindowInsetsCompat.Type.displayCutout())
            v.setPadding(b.left, b.top, b.right, b.bottom)
            WindowInsetsCompat.CONSUMED
        }

        if (!WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER) ||
            !WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)) {
            showRecovery("This phone's Android System WebView is too old. Update it from the Play Store, then open PixelBro again.")
            return
        }
        WebViewCompat.addWebMessageListener(webView, "PBNative", setOf(ORIGIN)) { _: WebView, message: WebMessageCompat, origin: Uri, isMainFrame: Boolean, reply: JavaScriptReplyProxy ->
            // Only the app's own page in the main frame (never a game in a frame) may use the bridge
            if (isMainFrame && origin.toString().trimEnd('/') == ORIGIN) onBridgeMessage(message.data ?: "", reply)
        }
        WebViewCompat.addDocumentStartJavaScript(webView, SHIM, setOf(ORIGIN))
        webView.webViewClient = Client()
        webView.webChromeClient = Chrome()

        api.onRevoked = { main.post { signedOut("PixelBro no longer recognises this phone (it was removed or its key changed). Pair it again with a new code.") } }
        events.onEvent = { type, data -> main.post { liveEvent(type, data) } }
        events.onState = { on -> main.post {
            emit("ws_state", JSONObject().put("connected", on).put("local", false))
            if (on) { events.send(workerHello()); maybeCheckUpdate(600_000) }
        } }
        updater.onUpdate = { emit("apk", updater.statusDict()) }
        updater.onConfirmNeeded = { _ -> main.post { showPendingConfirm() } }
        store.report = { body -> if (paired) scope.launch(Dispatchers.IO) { runCatching { api.json("/api/v1/ios-app/report", "POST", body) } } }

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() { if (pageLoaded) emit("back", JSONObject.NULL) else moveTaskToBack(true) }
        })
        start()
    }

    private fun start() {
        // Debug builds: `adb shell am start -n …/.MainActivity --es pairCode CODE --es pairName NAME --ez resetPairing true`
        if (debuggable) {
            if (intent.getBooleanExtra("resetPairing", false)) { Identity.reset(); paired = false }
            val code = intent.getStringExtra("pairCode")
            if (!paired && code != null) {
                val name = intent.getStringExtra("pairName") ?: "PixelBro app (emulator test)"
                scope.launch {
                    val ok = withContext(Dispatchers.IO) { runCatching { api.pair(code, name) }.onFailure { Log.w(TAG, "pairing failed: ${it.message}") }.isSuccess }
                    paired = ok
                    loadPage()
                    if (ok) { events.start(); checkUpdate() }
                }
                return
            }
        }
        loadPage()
        if (paired) { events.start(); scope.launch { checkUpdate() } }
        NotifyService.start(this)  // the background link for notifications, when they're on
        pendingNotifyOpen = intent.getStringExtra("notifyChat")
        pendingNotifyMessage = intent.getLongExtra("notifyMessage", 0L)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        // A tapped notification while the app was running: open its chat
        intent.getStringExtra("notifyChat")?.let {
            emit("notify_open", JSONObject().put("chat_id", it).put("message_id", intent.getLongExtra("notifyMessage", 0L)))
        }
    }

    private fun notifyStatus(): JSONObject {
        val granted = androidx.core.app.NotificationManagerCompat.from(this).areNotificationsEnabled()
        val asked = getSharedPreferences("notify", MODE_PRIVATE).getBoolean("asked", false)
        return JSONObject().put("supported", true).put("platform", "android")
            .put("permission", if (granted) "authorized" else if (asked) "denied" else "notDetermined")
            .put("registered", NotifyService.enabled(this) && granted).put("error", "")
    }

    private suspend fun notifyRequest(): JSONObject {
        var granted = androidx.core.app.NotificationManagerCompat.from(this).areNotificationsEnabled()
        if (!granted && Build.VERSION.SDK_INT >= 33) {
            val wait = kotlinx.coroutines.CompletableDeferred<Boolean>()
            notifyPermission = wait
            askNotify.launch(android.Manifest.permission.POST_NOTIFICATIONS)
            granted = wait.await()
        }
        getSharedPreferences("notify", MODE_PRIVATE).edit().putBoolean("asked", true).apply()
        if (granted) {
            NotifyService.setEnabled(this, true)
            withContext(Dispatchers.IO) { runCatching { api.json("/api/v1/notify/device", "POST", JSONObject().put("platform", "android")) } }
        }
        return notifyStatus()
    }

    override fun onResume() {
        super.onResume()
        resumedNow = true
        NotifyService.appInForeground = true
        showPendingConfirm()
        if (!wasInBackground) return
        wasInBackground = false
        val away = if (backgroundedAt > 0) System.currentTimeMillis() - backgroundedAt else 0L
        backgroundedAt = 0L
        // A short trip to another app returns to the same session (the person may have chosen "next time I open the app")
        if (store.hasPending && away >= FRESH_START_MS) loadPage() else emit("lifecycle", "active")
        if (paired) { events.start(); maybeCheckUpdate(600_000) }
    }

    override fun onPause() {
        super.onPause()
        resumedNow = false
        NotifyService.appInForeground = false
    }

    override fun onStop() {
        super.onStop()
        wasInBackground = true
        backgroundedAt = System.currentTimeMillis()
        // A downloaded app update installs while PixelBro is in the background (Android asks first the first time)
        if (updater.ready && updater.canInstall) scope.launch(Dispatchers.IO) { runCatching { updater.install() } }
        events.stop()  // reconnect cleanly on return
    }

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    // ------------------------------------------------------------------ the page

    private fun loadPage() {
        pageLoaded = false
        if (store.prepareLaunch() == null) { showRecovery("PixelBro's screens are missing from this build. Build the app again."); return }
        store.rolledBack?.let { toast(it); store.rolledBack = null }
        webView.loadUrl("$ORIGIN/index.html")
        readyTimer?.let { main.removeCallbacks(it) }
        readyTimer = Runnable {
            if (store.startedReady) return@Runnable
            if (store.failTrialIfAny("it didn't start within 20 seconds (${store.lastJSError ?: "no error shown"})")) loadPage()
            else showRecovery("PixelBro's screens didn't start. ${store.lastJSError ?: ""}")
        }.also { main.postDelayed(it, 20_000) }
    }

    private fun pageReady() {
        pageLoaded = true
        store.ready { r -> main.postDelayed(r, 15_000) }
        store.justUpdated?.let { toast(it); store.justUpdated = null }
    }

    private fun showRecovery(text: String) {
        val tv = android.widget.TextView(this).apply {
            this.text = text; setTextColor(Color.WHITE); textSize = 17f; setPadding(64, 64, 64, 64)
        }
        root.removeAllViews(); root.addView(tv)
    }

    private fun toast(text: String) = android.widget.Toast.makeText(this, text, android.widget.Toast.LENGTH_LONG).show()

    /** Sends an event to the page (window.__pb.emit). */
    fun emit(type: String, data: Any?) {
        if (!pageLoaded) return
        val payload = when (data) { null -> "null"; is String -> JSONObject.quote(data); else -> data.toString() }
        main.post { webView.evaluateJavascript("window.__pb && window.__pb.emit(${JSONObject.quote(type)}, $payload)", null) }
    }

    // ------------------------------------------------------------------ updates

    private fun maybeCheckUpdate(olderThanMs: Long) {
        if (System.currentTimeMillis() - lastCheck > olderThanMs) scope.launch { checkUpdate() }
    }

    private suspend fun checkUpdate(): JSONObject {
        if (!paired) return store.statusDict()
        lastCheck = System.currentTimeMillis()
        checkApp()
        val status = withContext(Dispatchers.IO) { store.check(api) }
        emit("update", status)
        if (store.hasPending && (!pageLoaded || wasInBackground)) loadPage()
        return status
    }

    /** Android's "Update PixelBro?" confirmation (first app update only), shown when PixelBro is in front. */
    private fun showPendingConfirm() {
        val i = updater.pendingConfirm ?: return
        if (!resumedNow) return
        updater.pendingConfirm = null
        runCatching { startActivity(i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
    }

    private fun checkApp() {
        if (paired) scope.launch(Dispatchers.IO) { updater.check() }
    }

    // ------------------------------------------------------------------ live events

    private fun liveEvent(type: String, data: Any?) {
        val obj = data as? JSONObject
        when (type) {
            "device_revoked" -> if (obj?.optString("device_id") == Identity.deviceId && Identity.deviceId != null) {
                signedOut("The host removed this phone. Ask for a new code to pair it again."); return
            }
            "ios_app_release" -> scope.launch { checkUpdate() }
            "android_app_release" -> checkApp()
            "phone_job" -> obj?.let { handleJob(it) }
            "phone_worker" -> { workerAccepted = obj?.optBoolean("enabled") == true; emit("worker", workerDict()) }
        }
        emit("ws", JSONObject().put("type", type).put("data", data ?: JSONObject.NULL))
    }

    private fun signedOut(reason: String) {
        if (!paired) return
        events.stop()
        Identity.reset()
        paired = false
        signedOutReason = reason
        emit("signed_out", JSONObject().put("reason", reason))
    }

    // ------------------------------------------------------------------ the bridge

    private fun onBridgeMessage(text: String, reply: JavaScriptReplyProxy) {
        val msg = runCatching { JSONObject(text) }.getOrNull() ?: return
        val id = msg.opt("id")
        val method = msg.optString("method")
        val args = msg.optJSONObject("args") ?: JSONObject()
        scope.launch {
            val out = JSONObject().put("id", id)
            try {
                out.put("ok", true).put("value", handle(method, args) ?: JSONObject.NULL)
            } catch (e: Exception) {
                Log.w(TAG, "bridge $method failed: ${e.javaClass.simpleName}: ${e.message}")
                out.put("ok", false).put("error", e.message ?: "Failed")
            }
            reply.postMessage(out.toString())
        }
    }

    private fun shellInfo(): JSONObject = JSONObject()
        .put("shell", WebAppStore.SHELL_VERSION).put("build", store.build).put("version", store.version)
        .put("factory", store.isFactory).put("factoryBuild", store.factoryBuild).put("keyPinned", store.keyPinned)
        .put("update", store.statusDict()).put("model", Build.MODEL ?: "Android phone").put("platform", "android")
        .put("thermal", thermal()).put("secureEnclave", Identity.hardwareBacked).put("deviceId", Identity.deviceId ?: "")
        .put("ai", ai.statusDict())
        .put("worker", workerDict())
        .put("prefs", JSONObject().put("answerOnPhone", prefs.getBoolean("answerOnPhone", true)).put("processPhotos", false)
            .put("theme", prefs.getString("theme", "")).put("appearance", prefs.getString("appearance", "")))
        .put("connected", events.connected).put("local", false).put("localHost", "")
        .put("remote", api.remoteBase.toString().trimEnd('/')).put("remoteHost", api.remoteBase.host).put("searching", false)
        .put("nativeTabs", false)  // the page draws its own tab bar
        .put("apk", updater.statusDict())

    private val workerEnabled get() = prefs.getBoolean("helpTheMac", true)
    private fun workerDict() = JSONObject().put("enabled", workerEnabled && ai.isAvailable).put("accepted", workerAccepted)
        .put("jobsDone", jobsDone).put("current", workerCurrent)

    /** The WebSocket message that offers (or withdraws) help with chat jobs. */
    private fun workerHello(): JSONObject {
        val on = workerEnabled && ai.isAvailable
        return JSONObject().put("action", "phone_worker").put("enabled", on)
            .put("caps", if (on) JSONArray().put("chat") else JSONArray()).put("model", PhoneAI.NAME)
    }

    /** A chat job from the server (only ever this phone's owner's own chat). */
    private fun handleJob(job: JSONObject) {
        val id = job.optString("job_id").takeIf { it.isNotEmpty() } ?: return
        if (!workerEnabled || job.optString("kind") != "chat") {
            scope.launch(Dispatchers.IO) { runCatching { api.json("/api/v1/phone/jobs/$id/result", "POST", JSONObject().put("ok", false).put("error", "This phone doesn't do ${job.optString("kind")} jobs")) } }
            return
        }
        workerCurrent = "Answering a chat"; emit("worker", workerDict())
        scope.launch {
            val result = try {
                val msgs = job.optJSONArray("messages") ?: JSONArray()
                val turns = (0 until msgs.length()).map { msgs.getJSONObject(it) }.map { PhoneAI.Turn(it.optString("role"), it.optString("content")) }.toMutableList()
                val latest = turns.removeLastOrNull()?.content ?: ""
                val text = withContext(Dispatchers.IO) { ai.reply(job.optString("system"), turns, latest) }
                jobsDone += 1
                JSONObject().put("ok", true).put("text", text)
            } catch (e: Exception) { JSONObject().put("ok", false).put("error", e.message ?: "failed") }
            withContext(Dispatchers.IO) { runCatching { api.json("/api/v1/phone/jobs/$id/result", "POST", result) } }
            workerCurrent = ""; emit("worker", workerDict())
        }
    }

    private fun thermal(): String = when ((getSystemService(POWER_SERVICE) as PowerManager).currentThermalStatus) {
        PowerManager.THERMAL_STATUS_NONE -> "Normal"
        PowerManager.THERMAL_STATUS_LIGHT -> "Warm"
        PowerManager.THERMAL_STATUS_MODERATE, PowerManager.THERMAL_STATUS_SEVERE -> "Hot"
        else -> "Very hot"
    }

    private suspend fun handle(method: String, a: JSONObject): Any? = when (method) {
        "shell.info" -> shellInfo()
        "shell.ready" -> { pageReady(); true }
        "shell.error" -> { store.lastJSError = a.optString("message"); Log.w(TAG, "page error: ${a.optString("message")}"); true }
        "shell.chrome" -> { applyChrome(a); true }
        "shell.haptic" -> {
            webView.performHapticFeedback(when (a.optString("kind")) {
                "success" -> HapticFeedbackConstants.CONFIRM
                "warning", "error" -> HapticFeedbackConstants.REJECT
                "soft" -> HapticFeedbackConstants.CLOCK_TICK
                else -> HapticFeedbackConstants.VIRTUAL_KEY
            }); true
        }
        "shell.biometric" -> biometric(a.optString("reason", "Confirm it's you"))
        "shell.openURL" -> {
            val u = Uri.parse(a.optString("url"))
            if (u.scheme == "http" || u.scheme == "https") { startActivity(Intent(Intent.ACTION_VIEW, u)); true } else false
        }
        "shell.copy" -> {
            val clip = ClipData.newPlainText("PixelBro", a.optString("text"))
            if (a.optDouble("expires", 0.0) > 0) clip.description.extras = PersistableBundle().apply { putBoolean(ClipDescription.EXTRA_IS_SENSITIVE, true) }
            (getSystemService(CLIPBOARD_SERVICE) as ClipboardManager).setPrimaryClip(clip); true
        }
        "shell.share" -> share(a)
        "notify.status" -> notifyStatus()
        "notify.request" -> notifyRequest()
        "notify.disable" -> {
            NotifyService.setEnabled(this, false)
            withContext(Dispatchers.IO) { runCatching { api.json("/api/v1/notify/device", "DELETE", null) } }
            true
        }
        "notify.pending" -> JSONObject().apply {
            pendingNotifyOpen?.let { put("chat_id", it); put("message_id", pendingNotifyMessage) }
            pendingNotifyOpen = null; pendingNotifyMessage = 0L
        }
        "shell.checkUpdate" -> checkUpdate()
        "shell.applyUpdate" -> { if (store.hasPending) loadPage(); true }
        "shell.updateUI" -> true   // the page asks "new version ready, restart?" itself (Android never showed a banner)
        "shell.resetToFactory" -> { store.resetToFactory(); loadPage(); true }
        "shell.exit" -> { moveTaskToBack(true); true }

        "auth.state" -> JSONObject().put("paired", paired).put("reason", signedOutReason ?: "")
        "auth.pair" -> {
            val code = a.optString("code").trim()
            val name = a.optString("name").trim().ifEmpty { Build.MODEL ?: "Android phone" }
            withContext(Dispatchers.IO) { api.pair(code, name) }
            paired = true; signedOutReason = null
            events.start()
            scope.launch { checkUpdate() }
            true
        }
        "auth.unpair" -> {
            events.stop(); Identity.reset(); paired = false; signedOutReason = null
            emit("signed_out", JSONObject().put("reason", "")); true
        }
        "auth.setRemote" -> {
            val u = a.optString("url").trim().toHttpUrlOrNull()
            if (u == null || u.scheme != "https") throw Exception("Use an https:// address.")
            api.remoteBase = u; true
        }
        "net.relocate" -> true
        "ws.send" -> { events.send(a); true }

        "ai.status" -> { ai.refresh(); ai.statusDict() }
        "ai.download" -> { scope.launch { ai.download() }; ai.statusDict() }
        "ai.stream" -> {
            if (!ai.isAvailable) throw Exception(ai.statusText)
            val id = a.optString("id")
            val hist = a.optJSONArray("history") ?: JSONArray()
            val turns = (0 until hist.length()).map { hist.getJSONObject(it) }.map { PhoneAI.Turn(it.optString("role", "user"), it.optString("content")) }
            scope.launch {
                try {
                    val text = withContext(Dispatchers.IO) {
                        ai.reply(a.optString("system"), turns, a.optString("latest")) { partial -> emit("ai_stream", JSONObject().put("id", id).put("text", partial)) }
                    }
                    emit("ai_stream", JSONObject().put("id", id).put("text", text).put("done", true))
                } catch (e: Exception) {
                    emit("ai_stream", JSONObject().put("id", id).put("error", e.message ?: "failed"))
                }
            }
            true
        }
        "local.list" -> localChats.list()
        "local.create" -> { if (!ai.isAvailable) throw Exception(ai.statusText); localChats.create() }
        "local.append" -> { localChats.append(a.optString("id"), a.optString("role", "user"), a.optString("content")); true }
        "local.delete" -> { localChats.delete(a.optString("id")); true }
        "worker.set" -> {
            prefs.edit().putBoolean("helpTheMac", a.optBoolean("enabled", true)).apply()
            events.send(workerHello())
            workerDict()
        }
        "prefs.set" -> {
            prefs.edit().apply {
                a.optString("theme").takeIf { it.isNotEmpty() && it.length < 40 }?.let { putString("theme", it) }
                a.optString("appearance").takeIf { it in setOf("auto", "light", "dark") }?.let { putString("appearance", it) }
                if (a.has("answerOnPhone")) putBoolean("answerOnPhone", a.optBoolean("answerOnPhone"))
            }.apply(); true
        }
        "http.fetch" -> withContext(Dispatchers.IO) { httpFetch(a) }
        "app.status" -> updater.statusDict()
        "app.check" -> withContext(Dispatchers.IO) { updater.check(); updater.statusDict() }
        "app.install" -> withContext(Dispatchers.IO) { updater.install() }
        "app.allowInstalls" -> {
            startActivity(Intent(android.provider.Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:$packageName"))); true
        }
        else -> if (method.startsWith("images.")) throw Exception("Pictures on the phone are iPhone-only for now.")
                else throw Exception("Unknown request $method")
    }

    /** The theme's colours for the system bars (the page sends them whenever the theme or light/dark changes). */
    private fun applyChrome(a: JSONObject) {
        chromeScheme = a.optString("scheme", "dark")
        val light = when (chromeScheme) {
            "light" -> true
            "dark" -> false
            else -> (resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) != Configuration.UI_MODE_NIGHT_YES
        }
        a.optString("bg").takeIf { it.matches(Regex("^#[0-9a-fA-F]{6}$")) }?.let { root.setBackgroundColor(Color.parseColor(it)) }
        WindowCompat.getInsetsController(window, root).apply {
            isAppearanceLightStatusBars = light
            isAppearanceLightNavigationBars = light
        }
    }

    private suspend fun biometric(reason: String): Boolean {
        val allowed = BiometricManager.Authenticators.BIOMETRIC_STRONG or BiometricManager.Authenticators.DEVICE_CREDENTIAL
        if (BiometricManager.from(this).canAuthenticate(allowed) != BiometricManager.BIOMETRIC_SUCCESS) return true  // no screen lock set
        return suspendCancellableCoroutine { cont ->
            val prompt = BiometricPrompt(this, ContextCompat.getMainExecutor(this), object : BiometricPrompt.AuthenticationCallback() {
                override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) { if (cont.isActive) cont.resume(true) }
                override fun onAuthenticationError(errorCode: Int, errString: CharSequence) { if (cont.isActive) cont.resume(false) }
            })
            prompt.authenticate(BiometricPrompt.PromptInfo.Builder().setTitle("PixelBro").setSubtitle(reason)
                .setAllowedAuthenticators(allowed).build())
        }
    }

    private suspend fun share(a: JSONObject): Boolean {
        val send = Intent(Intent.ACTION_SEND)
        a.optString("text").takeIf { it.isNotEmpty() }?.let { send.putExtra(Intent.EXTRA_TEXT, it); send.type = "text/plain" }
        val path = a.optString("path")
        if (path.startsWith("/")) {
            val (file, mime) = withContext(Dispatchers.IO) {
                api.exchange(path).use { r ->
                    if (!r.isSuccessful) throw Exception("Couldn't load that file.")
                    val name = path.substringBefore("?").substringAfterLast("/").ifEmpty { "file" }
                    val dir = File(cacheDir, "share").apply { mkdirs() }
                    val f = File(dir, name)
                    f.outputStream().use { out -> r.body.byteStream().copyTo(out) }
                    f to (r.header("Content-Type") ?: "application/octet-stream")
                }
            }
            send.putExtra(Intent.EXTRA_STREAM, FileProvider.getUriForFile(this, "$packageName.files", file))
            send.type = mime.substringBefore(";")
            send.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        if (send.type == null) return false
        startActivity(Intent.createChooser(send, null))
        return true
    }

    /** Same-origin requests with a body (the page's fetch POST/PUT/PATCH/DELETE, and photo uploads). */
    private fun httpFetch(a: JSONObject): JSONObject {
        val path = a.optString("path")
        val method = a.optString("method", "POST").uppercase()
        val hdrs = a.optJSONObject("headers") ?: JSONObject()
        val body = Base64.decode(a.optString("body"), Base64.DEFAULT)
        val type = hdrs.optString("content-type").ifEmpty { null }
        try {
            val resp = if (path == "/_native/upload") {
                // A file the page picked: posted to the library as a multipart upload
                val name = Uri.decode(hdrs.optString("x-filename", "file")).replace("\"", "")
                val boundary = "pixelbro-${UUID.randomUUID()}"
                val head = "--$boundary\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n${hdrs.optString("x-chat-id")}\r\n" +
                    "--$boundary\r\nContent-Disposition: form-data; name=\"file\"; filename=\"$name\"\r\nContent-Type: ${type ?: "application/octet-stream"}\r\n\r\n"
                val multipart = head.toByteArray() + body + "\r\n--$boundary--\r\n".toByteArray()
                api.exchange("/api/v1/uploads", "POST", multipart, "multipart/form-data; boundary=$boundary")
            } else {
                val extra = mutableMapOf<String, String>()
                hdrs.optString("accept").takeIf { it.isNotEmpty() }?.let { extra["Accept"] = it }
                api.exchange(path, method, body, type, extra)
            }
            resp.use { r ->
                val bytes = r.body.bytes()
                return JSONObject().put("status", r.code)
                    .put("headers", JSONObject().put("content-type", r.header("Content-Type") ?: "application/json"))
                    .put("body", Base64.encodeToString(bytes, Base64.NO_WRAP))
            }
        } catch (e: IOException) {
            val b = JSONObject().put("detail", "PixelBro can't be reached right now.").put("offline", true).toString()
            return JSONObject().put("status", 502).put("headers", JSONObject().put("content-type", "application/json"))
                .put("body", Base64.encodeToString(b.toByteArray(), Base64.NO_WRAP))
        }
    }

    // ------------------------------------------------------------------ serving the page

    private inner class Client : WebViewClient() {
        override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse? {
            val url = request.url
            if (url.host != HOST) return null
            val path = url.encodedPath ?: "/"
            return if (path.startsWith("/api/") || path.startsWith("/static/")) proxy(request, path + (url.encodedQuery?.let { "?$it" } ?: ""))
            else bundleFile(path)
        }

        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
            val u = request.url
            if (u.host == HOST) return false
            if (request.isForMainFrame && (u.scheme == "http" || u.scheme == "https")) runCatching { startActivity(Intent(Intent.ACTION_VIEW, u)) }
            return true
        }

        override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
            store.failTrialIfAny("the page crashed")
            recreate()
            return true
        }
    }

    private inner class Chrome : WebChromeClient() {
        override fun onConsoleMessage(m: ConsoleMessage): Boolean {
            if (debuggable) Log.i(TAG, "[page] ${m.message()}")
            return true
        }

        override fun onShowFileChooser(view: WebView, callback: ValueCallback<Array<Uri>>, params: FileChooserParams): Boolean {
            fileCallback?.onReceiveValue(null)
            fileCallback = callback
            // The page asks for e.g. "image/*,video/*" (photos and videos) or nothing (any file)
            val types = params.acceptTypes.flatMap { it.split(",") }.map { it.trim().lowercase() }.filter { it.isNotEmpty() }
            val images = types.any { it.startsWith("image/") }
            val videos = types.any { it.startsWith("video/") }
            val visualOnly = types.isNotEmpty() && types.all { it.startsWith("image/") || it.startsWith("video/") }
            try {
                when {
                    visualOnly -> pickMedia.launch(PickVisualMediaRequest(when {
                        images && videos -> ActivityResultContracts.PickVisualMedia.ImageAndVideo
                        videos -> ActivityResultContracts.PickVisualMedia.VideoOnly
                        else -> ActivityResultContracts.PickVisualMedia.ImageOnly
                    }))
                    types.size == 1 -> pickFiles.launch(types[0])
                    else -> pickFiles.launch("*/*")
                }
            } catch (e: Exception) {
                fileCallback?.onReceiveValue(null); fileCallback = null
                return false
            }
            return true
        }
    }

    private fun mime(name: String): String = when (name.substringAfterLast('.', "").lowercase()) {
        "html" -> "text/html"; "js", "mjs" -> "text/javascript"; "css" -> "text/css"; "json" -> "application/json"
        "svg" -> "image/svg+xml"; "woff2" -> "font/woff2"; "txt" -> "text/plain"
        else -> MimeTypeMap.getSingleton().getMimeTypeFromExtension(name.substringAfterLast('.', "").lowercase()) ?: "application/octet-stream"
    }

    private fun bundleFile(path: String): WebResourceResponse {
        val f = store.file(Uri.decode(path)) ?: return error(404, "Not found")
        return WebResourceResponse(mime(f.name), "utf-8", 200, "OK", mapOf("Cache-Control" to "no-store"), f.inputStream())
    }

    private fun error(status: Int, detail: String, offline: Boolean = false): WebResourceResponse {
        val body = JSONObject().put("detail", detail).apply { if (offline) put("offline", true) }.toString().toByteArray()
        return WebResourceResponse("application/json", "utf-8", status, if (status == 404) "Not Found" else "Error",
            mapOf("Cache-Control" to "no-store"), ByteArrayInputStream(body))
    }

    /** GETs to the server, streamed (pictures, songs and videos included, with byte ranges for seeking). */
    private fun proxy(request: WebResourceRequest, path: String): WebResourceResponse {
        if (request.method != "GET" && request.method != "HEAD") return error(405, "Send this through the app's bridge.")
        val headers = mutableMapOf<String, String>()
        request.requestHeaders["Range"]?.let { headers["Range"] = it }
        request.requestHeaders["Accept"]?.let { headers["Accept"] = it }
        return try {
            val r = api.exchange(path, "GET", headers = headers)
            val type = r.header("Content-Type") ?: "application/octet-stream"
            val out = mutableMapOf("Cache-Control" to "no-store", "Access-Control-Allow-Origin" to ORIGIN)
            listOf("Content-Range", "Accept-Ranges", "Content-Length").forEach { h -> r.header(h)?.let { out[h] = it } }
            // A page the server sends (a game) runs sandboxed: no access to the app or the bridge
            if (type.startsWith("text/html")) out["Content-Security-Policy"] = "sandbox allow-scripts allow-pointer-lock"
            val reason = r.message.ifEmpty { if (r.code in 200..299) "OK" else "Error" }
            WebResourceResponse(type.substringBefore(";").trim(), type.substringAfter("charset=", "").ifEmpty { null },
                r.code, reason, out, r.body.byteStream())
        } catch (e: IOException) {
            error(502, "PixelBro can't be reached right now.", offline = true)
        }
    }
}
