// AlertNotifier.kt - Android notification channel setup and heads-up alert mirroring
// Implementation details:
// Registers three notification channels: silent ongoing status for the foreground WebSocket service,
// high-importance Security Alerts mirroring SEC-<N> GDI banners, and high-importance Thermal Alerts
// mirroring CPU/GPU GDI threshold warnings. Guards POST_NOTIFICATIONS on Android 13+ (API 33+).

package dev.kiko.alerts.notifications

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import dev.kiko.alerts.MainActivity
import dev.kiko.alerts.R
import dev.kiko.alerts.data.AlertItem

object AlertNotifier {
    const val CHANNEL_STATUS = "kiko_bridge_status"
    const val CHANNEL_SECURITY = "kiko_security_alerts"
    const val CHANNEL_THERMAL = "kiko_thermal_alerts"
    const val SERVICE_NOTIFICATION_ID = 1001

    fun ensureChannels(context: Context) {
        val mgr = context.getSystemService(NotificationManager::class.java) ?: return

        val statusChannel = NotificationChannel(
            CHANNEL_STATUS,
            "Bridge Connection Status",
            NotificationManager.IMPORTANCE_LOW,
        ).apply {
            description = "Quiet persistent status for the LAN/Tailscale connection to Kiko on PC"
            setShowBadge(false)
        }

        val securityChannel = NotificationChannel(
            CHANNEL_SECURITY,
            "Security Alerts",
            NotificationManager.IMPORTANCE_HIGH,
        ).apply {
            description = "Suspicious process, Windows service, and socket alerts mirrored from PC"
            enableVibration(true)
        }

        val thermalChannel = NotificationChannel(
            CHANNEL_THERMAL,
            "Thermal Alerts",
            NotificationManager.IMPORTANCE_HIGH,
        ).apply {
            description = "CPU and GPU temperature threshold warnings mirrored from PC"
            enableVibration(true)
        }

        mgr.createNotificationChannels(listOf(statusChannel, securityChannel, thermalChannel))
    }

    fun buildServiceNotification(context: Context, statusTitle: String, detailText: String): Notification {
        ensureChannels(context)
        val openIntent = PendingIntent.getActivity(
            context,
            0,
            Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        return NotificationCompat.Builder(context, CHANNEL_STATUS)
            .setSmallIcon(R.drawable.ic_kiko_notif)
            .setContentTitle(statusTitle)
            .setContentText(detailText)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setContentIntent(openIntent)
            .build()
    }

    fun postAlert(context: Context, item: AlertItem) {
        ensureChannels(context)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            val granted = ContextCompat.checkSelfPermission(
                context,
                Manifest.permission.POST_NOTIFICATIONS,
            ) == PackageManager.PERMISSION_GRANTED
            if (!granted) return
        }

        val channelId = if (item.isSecurity) CHANNEL_SECURITY else CHANNEL_THERMAL
        val iconRes = if (item.isSecurity) R.drawable.ic_shield else R.drawable.ic_thermostat
        val openIntent = PendingIntent.getActivity(
            context,
            item.id.hashCode(),
            Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )

        val expandedText = buildString {
            append(item.body)
            if (item.path.isNotBlank()) {
                append("\nPath: ")
                append(item.path)
            }
            if (item.isSecurity) {
                append("\nOpen Kiko on PC to inspect, kill, allow, or ignore.")
            }
        }

        val notification = NotificationCompat.Builder(context, channelId)
            .setSmallIcon(iconRes)
            .setContentTitle(item.title)
            .setContentText(item.body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(expandedText))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setCategory(if (item.isSecurity) NotificationCompat.CATEGORY_ALARM else NotificationCompat.CATEGORY_STATUS)
            .setAutoCancel(true)
            .setContentIntent(openIntent)
            .build()

        NotificationManagerCompat.from(context).notify(item.id.hashCode(), notification)
    }
}

