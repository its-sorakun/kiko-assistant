// KikoBridgeService.kt - Foreground service maintaining the authenticated OkHttp 5 WebSocket
// Implementation details:
// Connects to Kiko's tools/mobile_bridge.py server over LAN or Tailscale using Bearer token auth,
// keeps heartbeats alive with 25-second WebSocket pings, reconnects with bounded exponential backoff,
// and mirrors incoming security/thermal events straight to AlertStore and native Android notifications.

package dev.kiko.alerts.service

import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import dev.kiko.alerts.data.AlertItem
import dev.kiko.alerts.data.AlertStore
import dev.kiko.alerts.data.BridgeSettings
import dev.kiko.alerts.data.ConnectionState
import dev.kiko.alerts.data.SettingsStore
import dev.kiko.alerts.notifications.AlertNotifier
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.util.concurrent.TimeUnit
import kotlin.math.min

class KikoBridgeService : Service() {

    private val client = OkHttpClient.Builder()
        .pingInterval(25, TimeUnit.SECONDS)
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()

    private val handler = Handler(Looper.getMainLooper())
    private var webSocket: WebSocket? = null
    private var activeSettings: BridgeSettings = BridgeSettings()
    private var shouldRun = false
    private var reconnectDelayMs = 2000L

    private val reconnectRunnable = Runnable {
        if (shouldRun) openSocket()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        AlertStore.ensureLoaded(this)
        when (intent?.action) {
            ACTION_STOP -> {
                stopBridge()
                return START_NOT_STICKY
            }
            ACTION_TEST -> {
                val sent = webSocket?.send("""{"type":"test"}""") ?: false
                if (!sent) {
                    val fallback = AlertItem(
                        id = "LOCAL-TEST-${System.currentTimeMillis()}",
                        category = "thermal",
                        severity = "MEDIUM",
                        title = "Kiko Local Notification Test",
                        body = "Android heads-up channel is working (PC socket is currently offline).",
                        component = "Device",
                    )
                    AlertStore.addAlert(this, fallback)
                    AlertNotifier.postAlert(this, fallback)
                }
                return START_STICKY
            }
            else -> {
                activeSettings = SettingsStore.load(this)
                shouldRun = true
                AlertStore.setServiceRunning(true)
                val notif = AlertNotifier.buildServiceNotification(
                    this,
                    "Kiko Bridge",
                    if (activeSettings.isConfigured) "Connecting to ${activeSettings.wsUrl()}..." else "Configure PC host & token",
                )
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
                    startForeground(
                        AlertNotifier.SERVICE_NOTIFICATION_ID,
                        notif,
                        ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE,
                    )
                } else {
                    startForeground(AlertNotifier.SERVICE_NOTIFICATION_ID, notif)
                }
                reconnectDelayMs = 2000L
                closeSocketOnly()
                openSocket()
                return START_STICKY
            }
        }
    }

    override fun onDestroy() {
        shouldRun = false
        handler.removeCallbacks(reconnectRunnable)
        closeSocketOnly()
        client.dispatcher.executorService.shutdown()
        AlertStore.setServiceRunning(false)
        AlertStore.setConnectionState(ConnectionState.DISCONNECTED)
        super.onDestroy()
    }

    private fun stopBridge() {
        shouldRun = false
        handler.removeCallbacks(reconnectRunnable)
        closeSocketOnly()
        AlertStore.setServiceRunning(false)
        AlertStore.setConnectionState(ConnectionState.DISCONNECTED)
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    private fun closeSocketOnly() {
        handler.removeCallbacks(reconnectRunnable)
        webSocket?.close(1000, "Reconfiguring")
        webSocket = null
    }

    private fun updateServiceNotification(title: String, detail: String) {
        val mgr = getSystemService(NotificationManager::class.java) ?: return
        mgr.notify(
            AlertNotifier.SERVICE_NOTIFICATION_ID,
            AlertNotifier.buildServiceNotification(this, title, detail),
        )
    }

    private fun openSocket() {
        if (!activeSettings.isConfigured) {
            AlertStore.setConnectionState(
                ConnectionState.DISCONNECTED,
                error = "Enter PC IP, port, and KIKO_MOBILE_TOKEN in Connect tab.",
            )
            updateServiceNotification("Kiko Bridge · Needs setup", "Open Connect tab to pair with PC")
            return
        }

        val url = activeSettings.wsUrl()
        AlertStore.setConnectionState(ConnectionState.CONNECTING, hostLabel = url)
        updateServiceNotification("Kiko Bridge · Connecting", url)

        val request = try {
            Request.Builder()
                .url(url)
                .addHeader("Authorization", "Bearer ${activeSettings.token}")
                .build()
        } catch (e: IllegalArgumentException) {
            AlertStore.setConnectionState(ConnectionState.DISCONNECTED, error = "Invalid PC URL: $url")
            updateServiceNotification("Kiko Bridge · Invalid URL", url)
            return
        }

        webSocket = client.newWebSocket(request, BridgeListener(url))
    }

    private fun scheduleReconnect(url: String, errorMsg: String) {
        if (!shouldRun) return
        AlertStore.setConnectionState(ConnectionState.RECONNECTING, hostLabel = url, error = errorMsg)
        updateServiceNotification(
            "Kiko Bridge · Reconnecting",
            "Retrying in ${reconnectDelayMs / 1000}s ($url)",
        )
        handler.removeCallbacks(reconnectRunnable)
        handler.postDelayed(reconnectRunnable, reconnectDelayMs)
        reconnectDelayMs = min(reconnectDelayMs * 2L, 30_000L)
    }

    private inner class BridgeListener(private val url: String) : WebSocketListener() {
        override fun onOpen(webSocket: WebSocket, response: Response) {
            reconnectDelayMs = 2000L
            AlertStore.setConnectionState(ConnectionState.CONNECTED, hostLabel = url)
            updateServiceNotification("Kiko Bridge · Connected", "Mirroring GDI alerts from $url")
        }

        override fun onMessage(webSocket: WebSocket, text: String) {
            runCatching {
                val obj = JSONObject(text)
                when (obj.optString("type").lowercase()) {
                    "welcome" -> {
                        val hostname = obj.optString("hostname")
                        if (hostname.isNotBlank()) {
                            AlertStore.setConnectionState(ConnectionState.CONNECTED, hostLabel = "$hostname ($url)")
                            updateServiceNotification("Kiko Bridge · Connected", "Listening to $hostname")
                        }
                        val replay = obj.optJSONArray("recent_alerts")
                        if (replay != null) {
                            for (i in 0 until replay.length()) {
                                val item = AlertItem.fromJson(replay.getJSONObject(i))
                                AlertStore.addAlert(this@KikoBridgeService, item)
                            }
                        }
                    }
                    "alert" -> {
                        val item = AlertItem.fromJson(obj)
                        if (AlertStore.addAlert(this@KikoBridgeService, item)) {
                            AlertNotifier.postAlert(this@KikoBridgeService, item)
                        }
                    }
                }
            }
        }

        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
            if (code == 4001) {
                shouldRun = false
                AlertStore.setServiceRunning(false)
                AlertStore.setConnectionState(
                    ConnectionState.AUTH_FAILED,
                    hostLabel = url,
                    error = "Token rejected (4001). Check KIKO_MOBILE_TOKEN in PC .env.",
                )
                updateServiceNotification("Kiko Bridge · Auth failed", "Check pairing token in Connect tab")
                return
            }
            if (shouldRun) {
                scheduleReconnect(url, if (reason.isNotBlank()) reason else "Closed ($code)")
            }
        }

        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            if (shouldRun) {
                scheduleReconnect(url, t.message ?: "Network unreachable")
            }
        }
    }

    companion object {
        const val ACTION_START = "dev.kiko.alerts.action.START"
        const val ACTION_STOP = "dev.kiko.alerts.action.STOP"
        const val ACTION_TEST = "dev.kiko.alerts.action.TEST"

        fun start(context: Context) {
            val intent = Intent(context, KikoBridgeService::class.java).setAction(ACTION_START)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(intent)
            } else {
                context.startService(intent)
            }
        }

        fun stop(context: Context) {
            val intent = Intent(context, KikoBridgeService::class.java).setAction(ACTION_STOP)
            context.startService(intent)
        }

        fun sendTest(context: Context) {
            val intent = Intent(context, KikoBridgeService::class.java).setAction(ACTION_TEST)
            context.startService(intent)
        }
    }
}

