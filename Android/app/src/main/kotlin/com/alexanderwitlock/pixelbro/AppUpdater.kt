package com.alexanderwitlock.pixelbro

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.content.pm.PackageManager
import android.util.Base64
import android.util.Log
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest

/**
 * Updates the app's native part (the APK) from PixelBro's server, without a reinstall by hand. The screens update
 * separately as a signed web bundle (WebAppStore); this is for the rare changes to the Android shell itself.
 *
 * Checks, in order: the release manifest must carry a valid signature from the update key built into the app (the
 * same Ed25519 key as the bundles); the downloaded APK must match the manifest's size and SHA-256; and Android itself
 * installs it only if it's signed with the same app key as the installed app. The install goes through
 * PackageInstaller: the first update asks once ("Update PixelBro?") and needs "Install unknown apps" allowed for
 * PixelBro; after that the app is the installer of record and later updates can go through without asking.
 */
class AppUpdater(private val ctx: Context, private val api: Api, private val key: () -> ByteArray?) {
    companion object {
        const val APP_ID = "pixelbro-android-apk"
        const val ACTION_STATUS = "com.alexanderwitlock.pixelbro.INSTALL_STATUS"
        private const val TAG = "PixelBro"
        /** The live updater, for the install-status receiver */
        @Volatile var instance: AppUpdater? = null
    }

    var state = "idle"; private set           // idle, checking, up to date, downloading, ready, installing, failed
    var message = ""; private set
    var progress = 0.0; private set
    private var available: JSONObject? = null   // version_code, version_name, size, sha256
    private var apkFile: File? = null
    /** A confirmation screen Android wants shown (first update); shown when the app is in front */
    var pendingConfirm: Intent? = null
    var onUpdate: (() -> Unit)? = null
    var onConfirmNeeded: ((Intent) -> Unit)? = null

    init { instance = this }

    val currentCode: Long get() = ctx.packageManager.getPackageInfo(ctx.packageName, 0).longVersionCode
    val currentName: String get() = ctx.packageManager.getPackageInfo(ctx.packageName, 0).versionName ?: "?"
    val canInstall: Boolean get() = ctx.packageManager.canRequestPackageInstalls()
    val ready: Boolean get() = state == "ready" && apkFile?.isFile == true

    private fun set(s: String, m: String) { state = s; message = m; onUpdate?.invoke() }

    fun statusDict(): JSONObject = JSONObject().put("state", state).put("message", message).put("progress", progress)
        .put("current_code", currentCode).put("current_name", currentName).put("can_install", canInstall)
        .put("version_code", available?.optLong("version_code") ?: 0).put("version_name", available?.optString("version_name") ?: "")

    /** Asks the server for a newer signed APK and downloads it. Blocking: call off the main thread. One at a time:
     *  several triggers can arrive together (an announcement sends a screens event and an app event). */
    @Synchronized
    fun check() {
        if (state == "downloading" || state == "installing") return
        if (ready) { onUpdate?.invoke(); return }
        val pinned = key() ?: run { set("failed", "App updates aren't set up: the update key isn't built into this app."); return }
        set("checking", "Checking for an app update…")
        try {
            val rel = api.json("/api/v1/android-app/release?have=$currentCode")
            if (!rel.optBoolean("available") || rel.optBoolean("up_to_date")) { set("up to date", "The app is up to date"); return }
            val mdata = Base64.decode(rel.getString("manifest"), Base64.DEFAULT)
            val sig = Base64.decode(rel.getString("signature"), Base64.DEFAULT)
            if (!Ed25519.verify(pinned, sig, mdata)) { set("failed", "Refused an app update: its signature doesn't match the key built into this app."); return }
            val m = JSONObject(String(mdata, Charsets.UTF_8))
            val code = m.getLong("version_code")
            if (m.optString("app") != APP_ID || m.optInt("format") != 1) { set("failed", "Refused an app update: it isn't a PixelBro Android app."); return }
            if (code <= currentCode) { set("up to date", "The app is up to date"); return }
            available = m
            val dir = File(ctx.cacheDir, "update").apply { mkdirs() }
            val dest = File(dir, "PixelBro-$code.apk")
            if (!(dest.isFile && matches(dest, m))) download(code, m, dest)
            dir.listFiles()?.forEach { if (it != dest) it.delete() }
            apkFile = dest
            progress = 1.0
            set("ready", "Version ${m.optString("version_name")} · build $code is ready to install")
        } catch (e: Exception) {
            Log.w(TAG, "app update check failed: ${e.message}")
            set("failed", e.message ?: "The app update failed")
        }
    }

    private fun download(code: Long, m: JSONObject, dest: File) {
        val part = File(dest.path + ".part")
        val total = m.getLong("size")
        set("downloading", "Downloading the app update…")
        api.exchange("/api/v1/android-app/apk/$code").use { r ->
            if (!r.isSuccessful) throw ApiException(r.code, "Couldn't download the app update (${r.code})")
            r.body.byteStream().use { input ->
                part.outputStream().use { out ->
                    val buf = ByteArray(256 * 1024)
                    var done = 0L
                    var lastReport = 0L
                    while (true) {
                        val n = input.read(buf)
                        if (n < 0) break
                        out.write(buf, 0, n)
                        done += n
                        if (done > total) throw ApiException(0, "The app update is bigger than its manifest says")
                        if (done - lastReport > 1_000_000) { lastReport = done; progress = done.toDouble() / total; onUpdate?.invoke() }
                    }
                }
            }
        }
        if (!matches(part, m)) { part.delete(); throw ApiException(0, "Refused an app update: the file doesn't match its signed manifest") }
        dest.delete()
        part.renameTo(dest)
    }

    private fun matches(f: File, m: JSONObject): Boolean {
        if (f.length() != m.getLong("size")) return false
        val md = MessageDigest.getInstance("SHA-256")
        f.inputStream().use { input -> val buf = ByteArray(256 * 1024); while (true) { val n = input.read(buf); if (n < 0) break; md.update(buf, 0, n) } }
        return md.digest().joinToString("") { "%02x".format(it) } == m.getString("sha256")
    }

    /** Hands the verified APK to Android's installer. Returns false when installing isn't allowed for PixelBro yet. */
    @Synchronized
    fun install(): Boolean {
        if (state == "installing") return true  // already handed to Android (one tap, one install)
        Log.i(TAG, "install: state=$state file=${apkFile?.path} exists=${apkFile?.isFile} canInstall=$canInstall")
        val f = apkFile?.takeIf { ready } ?: run { Log.w(TAG, "install: no verified update to install"); return false }
        if (!canInstall) { set("ready", "Allow PixelBro to install updates, then tap Install"); return false }
        val installer = ctx.packageManager.packageInstaller
        val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL).apply {
            setAppPackageName(ctx.packageName)
            setInstallReason(PackageManager.INSTALL_REASON_USER)
            // Without asking when Android allows it (the app installed itself before); otherwise Android asks once
            setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED)
            // Android 14+: PixelBro owns its own updates, so later ones can install without asking
            if (android.os.Build.VERSION.SDK_INT >= 34) setRequestUpdateOwnership(true)
        }
        val id = installer.createSession(params)
        installer.openSession(id).use { s ->
            s.openWrite("base.apk", 0, f.length()).use { out -> f.inputStream().use { it.copyTo(out) }; s.fsync(out) }
            val intent = Intent(ctx, InstallReceiver::class.java).setAction(ACTION_STATUS).setPackage(ctx.packageName)
            val pending = PendingIntent.getBroadcast(ctx, id, intent, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_MUTABLE)
            s.commit(pending.intentSender)
        }
        set("installing", "Installing the app update… PixelBro closes and updates.")
        return true
    }

    internal fun onInstallStatus(status: Int, msg: String?, confirm: Intent?) {
        Log.i(TAG, "install status $status ${msg ?: ""} confirm=${confirm != null}")
        when (status) {
            PackageInstaller.STATUS_PENDING_USER_ACTION -> {
                if (confirm != null) { pendingConfirm = confirm; onConfirmNeeded?.invoke(confirm) }
                set("installing", "Confirm the update to finish installing")
            }
            PackageInstaller.STATUS_SUCCESS -> set("idle", "Updated")
            PackageInstaller.STATUS_FAILURE_ABORTED -> set("ready", "The update was cancelled. Tap Install to try again.")
            else -> set("failed", "The app update didn't install: ${msg ?: "error $status"}")
        }
    }
}

/** Results from Android's installer for an update session. */
class InstallReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)
        val msg = intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE)
        val confirm = intent.getParcelableExtra(Intent.EXTRA_INTENT, Intent::class.java)
        AppUpdater.instance?.onInstallStatus(status, msg, confirm)
    }
}
