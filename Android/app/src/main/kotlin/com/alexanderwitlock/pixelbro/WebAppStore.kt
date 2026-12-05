package com.alexanderwitlock.pixelbro

import android.content.Context
import android.util.Base64
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest

/**
 * The app's screens and logic are the same signed web bundle the iPhone app runs (ios_app/web on the server). This
 * keeps the installed versions, checks and installs new ones the server publishes, and watches a new version
 * start, going back to the previous one if it doesn't. Only bundles signed with the Ed25519 key built into the app
 * (assets/factory/update_key.pub) are accepted; the built-in copy is trusted because the app itself is signed.
 */
class WebAppStore(private val ctx: Context) {
    companion object {
        /** The native features this shell offers (manifests carry `min_shell`). Same level as the iPhone shell. */
        const val SHELL_VERSION = 5  // 4: notifications (notify.*); 5: the page asks about updates (shell.updateUI), fresh start after 10 min away
        const val APP_ID = "pixelbro-ios"   // one bundle for both apps
        const val MAX_BYTES = 20 * 1024 * 1024
        private val SAFE = Regex("^[A-Za-z0-9_\\-./]+$")

        fun safe(path: String): Boolean {
            if (path.isEmpty() || path.startsWith("/") || path.startsWith(".") || path.length >= 200 || !SAFE.matches(path)) return false
            return path.split("/").none { it == ".." || it == "." || it.isEmpty() }
        }
    }

    data class Manifest(val build: Int, val version: String, val minShell: Int, val files: Map<String, String>,
                        val codeHash: String, val app: String, val format: Int) {
        companion object {
            fun parse(o: JSONObject): Manifest {
                val f = o.getJSONObject("files")
                val files = f.keys().asSequence().associateWith { f.getString(it) }
                return Manifest(o.getInt("build"), o.optString("version", "?"), o.optInt("min_shell", 1), files,
                    o.optString("code_hash"), o.optString("app"), o.optInt("format"))
            }
        }
    }

    private class State(
        var active: Int? = null, var previous: Int? = null, var pending: Int? = null, var trial: Int? = null,
        var attempts: Int = 0, var bad: MutableList<Int> = mutableListOf(), var reachedReady: Int? = null,
    ) {
        fun toJson() = JSONObject().apply {
            put("active", active ?: JSONObject.NULL); put("previous", previous ?: JSONObject.NULL)
            put("pending", pending ?: JSONObject.NULL); put("trial", trial ?: JSONObject.NULL)
            put("attempts", attempts); put("bad", JSONArray(bad)); put("reachedReady", reachedReady ?: JSONObject.NULL)
        }
        companion object {
            fun from(o: JSONObject) = State(
                o.optIntOrNull("active"), o.optIntOrNull("previous"), o.optIntOrNull("pending"), o.optIntOrNull("trial"),
                o.optInt("attempts"), o.optJSONArray("bad")?.let { a -> MutableList(a.length()) { a.getInt(it) } } ?: mutableListOf(),
                o.optIntOrNull("reachedReady"))
            private fun JSONObject.optIntOrNull(k: String): Int? = if (isNull(k) || !has(k)) null else optInt(k)
        }
    }

    var phase = "idle"; private set
    var message = ""; private set
    var manifest: Manifest? = null; private set
    var directory: File? = null; private set
    var isFactory = true; private set
    var rolledBack: String? = null
    var justUpdated: String? = null
    var lastJSError: String? = null
    var startedReady = false; private set
    /** Sends a report to the server (which version runs, or why one was refused) */
    var report: ((JSONObject) -> Unit)? = null

    private val root = File(ctx.filesDir, "WebApp").apply { File(this, "builds").mkdirs() }
    private var state = State()
    private var factory: Manifest? = null
    private val pinnedKey: ByteArray? = loadPinnedKey()

    init {
        runCatching { state = State.from(JSONObject(File(root, "state.json").readText())) }
    }

    val keyPinned get() = pinnedKey != null
    /** The pinned update key (also checks Android app updates: AppUpdater) */
    val updateKey: ByteArray? get() = pinnedKey
    val build get() = manifest?.build ?: 0
    val version get() = manifest?.version ?: "?"
    val factoryBuild get() = factory?.build ?: 0
    val hasPending get() = state.pending != null

    fun statusDict(): JSONObject = JSONObject().put("state", if (hasPending) "ready" else phase).put("message", message)
        .put("pending", state.pending ?: 0)

    private fun save() = File(root, "state.json").writeText(state.toJson().toString())
    private fun dir(build: Int) = File(root, "builds/$build")
    private fun setPhase(p: String, m: String) { phase = p; message = m }

    var keyError: String? = null; private set

    /** The raw 32-byte Ed25519 key from update_key.pub (SubjectPublicKeyInfo: a fixed 12-byte header, then the key). */
    private fun loadPinnedKey(): ByteArray? = runCatching {
        val pem = ctx.assets.open("factory/update_key.pub").bufferedReader().readText()
        val der = Base64.decode(pem.lines().filter { !it.startsWith("-----") }.joinToString(""), Base64.DEFAULT)
        val header = byteArrayOf(0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00)
        require(der.size == 44 && der.copyOfRange(0, 12).contentEquals(header)) { "not an Ed25519 public key" }
        der.copyOfRange(12, 44)
    }.onFailure { keyError = "${it.javaClass.simpleName}: ${it.message}"; android.util.Log.w("PixelBro", "update key: $keyError") }.getOrNull()

    // ------------------------------------------------------------------ choosing what to run

    /** Picks the version to load: the newest working one, the built-in copy otherwise. */
    fun prepareLaunch(): File? {
        installFactoryIfNeeded()
        state.pending?.let { activate(it) }
        val t = state.trial
        if (t != null && t == state.active) {
            if (state.reachedReady == t) confirm(t)
            else {
                state.attempts += 1
                if (state.attempts > 2) fail(t, "it never finished starting in 2 tries (${lastJSError ?: "no error shown"})")
            }
            save()
        }
        startedReady = false
        val fb = factory?.build ?: 0
        val a = state.active
        val m = if (a != null && a !in state.bad && a > fb) readManifest(dir(a)) else null
        if (m != null) { manifest = m; directory = dir(a!!); isFactory = false }
        else {
            if (state.active != null) { state.active = null; state.trial = null; save() }
            manifest = factory; directory = factory?.let { dir(it.build) }; isFactory = true
        }
        return directory
    }

    private fun activate(build: Int) {
        val m = readManifest(dir(build)) ?: run { state.pending = null; save(); return }
        setPhase("idle", "Running ${m.version}")
        if (state.active != build) state.previous = state.active
        state.active = build; state.trial = build; state.attempts = 0; state.pending = null
        save()
    }

    /** The page says it's running. A trial version counts as working once it has reported in. */
    fun ready(confirmLater: (Runnable) -> Unit) {
        startedReady = true
        reportState(build, version, if (isFactory) "running built-in" else "running")
        val t = state.trial ?: return
        if (t != state.active || isFactory) return
        state.reachedReady = t
        save()
        confirmLater(Runnable { if (state.trial == t) { confirm(t); save() } })
    }

    private fun confirm(t: Int) {
        state.trial = null; state.attempts = 0; state.reachedReady = null
        val v = readManifest(dir(t))?.version ?: version
        justUpdated = "PixelBro updated to $v"
        reportState(t, v, "confirmed")
    }

    /** The page crashed or never started. Returns true when a trial version was dropped. */
    fun failTrialIfAny(why: String): Boolean {
        val t = state.trial ?: return false
        if (t != state.active || isFactory) return false
        fail(t, why); save()
        return true
    }

    private fun fail(build: Int, why: String) {
        if (build !in state.bad) state.bad.add(build)
        state.active = state.previous?.takeIf { it !in state.bad }
        state.previous = null; state.trial = null; state.attempts = 0; state.reachedReady = null
        rolledBack = "The new version didn't start, so PixelBro went back to the previous one."
        report?.invoke(JSONObject().put("build", build).put("version", readManifest(dir(build))?.version ?: "")
            .put("shell", SHELL_VERSION).put("state", "rolled back").put("why", why))
    }

    fun resetToFactory() { state.active = null; state.trial = null; state.pending = null; state.attempts = 0; save() }

    private fun reportState(build: Int, version: String, s: String) =
        report?.invoke(JSONObject().put("build", build).put("version", version).put("shell", SHELL_VERSION).put("state", s))

    // ------------------------------------------------------------------ the built-in copy

    private fun installFactoryIfNeeded() {
        val obj = runCatching { JSONObject(ctx.assets.open("factory/FactoryWebApp.json").bufferedReader().readText()) }.getOrNull() ?: return
        val mobj = obj.getJSONObject("manifest")
        val m = Manifest.parse(mobj)
        factory = m
        val d = dir(m.build)
        if (readManifest(d)?.let { it.build == m.build && it.codeHash == m.codeHash } == true) return
        runCatching { install(m, mobj.toString().toByteArray(), null, obj.getJSONObject("files"), d) }
    }

    // ------------------------------------------------------------------ updates from the server

    /** Asks the server for a newer signed version; downloads, verifies and stages it. Blocking. */
    fun check(api: Api): JSONObject {
        val key = pinnedKey ?: run {
            setPhase("not set up", "Remote updates aren't set up yet: create the update key on the server, then build the app once.")
            return statusDict()
        }
        if (hasPending) return statusDict()
        setPhase("checking", "Checking…")
        try {
            val rel = api.json("/api/v1/ios-app/release?have=$build")
            if (!rel.optBoolean("available")) { setPhase("up to date", "Nothing published yet"); return statusDict() }
            if (rel.optBoolean("up_to_date")) { setPhase("up to date", "Up to date ($version)"); return statusDict() }
            val mdata = Base64.decode(rel.getString("manifest"), Base64.DEFAULT)
            val sig = Base64.decode(rel.getString("signature"), Base64.DEFAULT)
            val files = rel.getJSONObject("files")
            setPhase("downloading", "Checking the new version…")
            if (!Ed25519.verify(key, sig, mdata)) throw refuse(rel.optInt("build"), "its signature doesn't match the key built into this app")
            val m = Manifest.parse(JSONObject(String(mdata, Charsets.UTF_8)))
            if (m.app != APP_ID || m.format != 1) throw refuse(m.build, "it isn't a PixelBro app bundle")
            if (m.build <= build) throw refuse(m.build, "it isn't newer than what's running")
            if (m.build in state.bad) { setPhase("up to date", "Build ${m.build} failed here before; waiting for a newer one"); return statusDict() }
            if (m.minShell > SHELL_VERSION) {
                setPhase("failed", "Version ${m.version} needs a newer app: build the Android app again.")
                return statusDict()
            }
            install(m, mdata, sig, files, dir(m.build))
            state.pending = m.build
            save()
            setPhase("ready", "Version ${m.version} is ready")
            reportState(m.build, m.version, "downloaded")
        } catch (e: ApiException) {
            setPhase("failed", e.message ?: "Update failed")
        } catch (e: Exception) {
            setPhase("failed", e.message ?: "Update failed")
        }
        return statusDict()
    }

    private fun refuse(build: Int, why: String): ApiException {
        report?.invoke(JSONObject().put("build", build).put("shell", SHELL_VERSION).put("state", "rejected").put("why", why))
        return ApiException(0, "Refused an update: $why.")
    }

    /** Writes a bundle to a temporary folder, checking every file against the manifest, then moves it into place. */
    private fun install(m: Manifest, manifestData: ByteArray, signature: ByteArray?, files: JSONObject, dest: File) {
        if ("index.html" !in m.files) throw ApiException(0, "The bundle has no index.html")
        val names = files.keys().asSequence().toSet()
        if (names != m.files.keys) throw ApiException(0, "The bundle's files don't match its manifest")
        val tmp = File(root, "builds/.tmp-${System.nanoTime()}")
        tmp.mkdirs()
        try {
            var total = 0
            for (path in names) {
                if (!safe(path)) throw ApiException(0, "Bad file in the bundle: $path")
                val data = Base64.decode(files.getString(path), Base64.DEFAULT)
                total += data.size
                if (total > MAX_BYTES) throw ApiException(0, "The bundle is too big")
                val hash = MessageDigest.getInstance("SHA-256").digest(data).joinToString("") { "%02x".format(it) }
                if (hash != m.files[path]) throw ApiException(0, "$path doesn't match the signed manifest")
                File(tmp, path).apply { parentFile?.mkdirs(); writeBytes(data) }
            }
            File(tmp, ".manifest.json").writeBytes(manifestData)
            signature?.let { File(tmp, ".signature").writeBytes(it) }
            dest.deleteRecursively()
            if (!tmp.renameTo(dest)) throw ApiException(0, "Couldn't install the update")
        } finally {
            tmp.deleteRecursively()
        }
        pruneOld(m.build)
    }

    private fun readManifest(d: File): Manifest? =
        runCatching { Manifest.parse(JSONObject(File(d, ".manifest.json").readText())) }.getOrNull()

    /** Keeps the running, previous, pending and built-in versions; removes the rest. */
    private fun pruneOld(also: Int) {
        val keep = listOfNotNull(state.active, state.previous, state.pending, state.trial, factory?.build, manifest?.build, also)
            .map { it.toString() }.toSet()
        File(root, "builds").listFiles()?.forEach { f ->
            if (!f.name.startsWith(".") && f.name !in keep && f.name.toIntOrNull() != null) f.deleteRecursively()
        }
    }

    /** The file for a path in the running bundle (never outside it). */
    fun file(path: String): File? {
        val d = directory ?: return null
        var p = path.trimStart('/')
        if (p.isEmpty()) p = "index.html"
        if (!safe(p) || manifest?.files?.containsKey(p) != true) return null
        return File(d, p)
    }
}

/** Ed25519 signature check (Tink's standalone verifier). */
object Ed25519 {
    fun verify(publicKey: ByteArray, signature: ByteArray, data: ByteArray): Boolean = try {
        com.google.crypto.tink.subtle.Ed25519Verify(publicKey).verify(signature, data); true
    } catch (_: java.security.GeneralSecurityException) { false }
}
