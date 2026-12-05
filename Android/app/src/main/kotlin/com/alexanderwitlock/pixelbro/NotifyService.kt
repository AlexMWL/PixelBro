package com.alexanderwitlock.pixelbro

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import org.json.JSONObject

/**
 * Notifications on Android (2026-11-19): with no Google push service, the app keeps a light link to PixelBro's server
 * in the background (the same WebSocket the app uses, LiveEvents) and shows each "notify" event the server sends
 * (backend/notify.py). Android requires a small permanent notification for that ("PixelBro is connected"; the user can
 * hide that channel). Started when notifications are switched on, at app launch and after a reboot (BootReceiver).
 */
class NotifyService : Service() {
    companion object {
        const val CH_LINK = "link"
        const val CH_EVENTS = "events"
        const val CH_REMINDERS = "reminders"
        private const val PREFS = "notify"
        @Volatile var appInForeground = false

        fun enabled(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getBoolean("enabled", false)

        fun setEnabled(ctx: Context, on: Boolean) {
            ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putBoolean("enabled", on).apply()
            if (on) start(ctx) else ctx.stopService(Intent(ctx, NotifyService::class.java))
        }

        fun start(ctx: Context) {
            if (!enabled(ctx) || !NotificationManagerCompat.from(ctx).areNotificationsEnabled()) return
            runCatching { ContextCompat.startForegroundService(ctx, Intent(ctx, NotifyService::class.java)) }
        }

        fun channels(ctx: Context) {
            val nm = ctx.getSystemService(NotificationManager::class.java)
            nm.createNotificationChannel(NotificationChannel(CH_LINK, "Connection to PixelBro", NotificationManager.IMPORTANCE_MIN)
                .apply { description = "Keeps PixelBro able to notify you. You can hide this one."; setShowBadge(false) })
            nm.createNotificationChannel(NotificationChannel(CH_EVENTS, "PixelBro", NotificationManager.IMPORTANCE_HIGH)
                .apply { description = "Replies, finished pictures, songs and videos, people you follow" })
            nm.createNotificationChannel(NotificationChannel(CH_REMINDERS, "Reminders", NotificationManager.IMPORTANCE_HIGH)
                .apply { description = "Reminders you asked PixelBro for, and the morning check-in" })
        }
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var events: LiveEvents? = null
    private var nextId = 100

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        channels(this)
        val link = NotificationCompat.Builder(this, CH_LINK).setSmallIcon(R.drawable.ic_notify)
            .setContentTitle("PixelBro is connected").setContentText("So it can notify you")
            .setOngoing(true).setSilent(true).setContentIntent(openIntent("")).build()
        if (Build.VERSION.SDK_INT >= 34) startForeground(1, link, ServiceInfo.FOREGROUND_SERVICE_TYPE_REMOTE_MESSAGING)
        else startForeground(1, link)
        Identity.init(this)
        if (!Identity.isPaired) { stopSelf(); return }
        val api = Api(this)
        events = LiveEvents(api, scope).also {
            it.onEvent = { type, data -> if (type == "notify" && data is JSONObject) show(data) }
            it.start()
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int = START_STICKY

    override fun onDestroy() {
        events?.stop()
        scope.cancel()
        super.onDestroy()
    }

    private fun openIntent(chatId: String, messageId: Long = 0L): PendingIntent {
        val i = Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            .putExtra("notifyChat", chatId).putExtra("notifyMessage", messageId)
        return PendingIntent.getActivity(this, chatId.hashCode(), i, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
    }

    private fun show(n: JSONObject) {
        val kind = n.optString("kind")
        if (kind == "reply" && appInForeground) return  // the open app already shows it
        if (!NotificationManagerCompat.from(this).areNotificationsEnabled()) return
        val chatId = n.optString("chat_id")
        val channel = if (kind == "reminder" || kind == "checkin") CH_REMINDERS else CH_EVENTS
        val note: Notification = NotificationCompat.Builder(this, channel).setSmallIcon(R.drawable.ic_notify)
            .setContentTitle(n.optString("title", "PixelBro")).setContentText(n.optString("body"))
            .setStyle(NotificationCompat.BigTextStyle().bigText(n.optString("body")))
            .setAutoCancel(true).setContentIntent(openIntent(chatId, n.optLong("message_id")))
            .setCategory(if (kind == "reminder") NotificationCompat.CATEGORY_REMINDER else NotificationCompat.CATEGORY_MESSAGE)
            .setPriority(NotificationCompat.PRIORITY_HIGH).build()
        val id = n.optString("collapse").takeIf { it.isNotEmpty() }?.hashCode() ?: nextId++
        runCatching { NotificationManagerCompat.from(this).notify(id, note) }
    }
}

/** Starts the notification link again after a reboot (when notifications are on). */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action == Intent.ACTION_BOOT_COMPLETED || intent.action == Intent.ACTION_MY_PACKAGE_REPLACED) {
            NotifyService.start(context)
        }
    }
}
