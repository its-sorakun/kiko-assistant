// SettingsStore.kt - SharedPreferences persistence for PC LAN/Tailscale WebSocket pairing config
// Implementation details:
// Stores host, port, and KIKO_MOBILE_TOKEN locally so background service restarts reconnect cleanly.

package dev.kiko.alerts.data

import android.content.Context

object SettingsStore {
    private const val PREFS_NAME = "kiko_bridge_settings"
    private const val KEY_HOST = "host"
    private const val KEY_PORT = "port"
    private const val KEY_TOKEN = "token"

    fun load(context: Context): BridgeSettings {
        val prefs = context.applicationContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        return BridgeSettings(
            host = prefs.getString(KEY_HOST, "") ?: "",
            port = prefs.getInt(KEY_PORT, 8765),
            token = prefs.getString(KEY_TOKEN, "") ?: "",
        )
    }

    fun save(context: Context, settings: BridgeSettings) {
        context.applicationContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putString(KEY_HOST, settings.host.trim())
            .putInt(KEY_PORT, settings.port)
            .putString(KEY_TOKEN, settings.token.trim())
            .apply()
    }
}

