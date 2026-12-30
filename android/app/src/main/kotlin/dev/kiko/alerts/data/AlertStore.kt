// AlertStore.kt - Shared reactive StateFlow store for live alerts, connection status, and history
// Implementation details:
// Bridges background KikoBridgeService events directly into Jetpack Compose state while persisting
// the newest 100 alerts in SharedPreferences so history survives process recreation.

package dev.kiko.alerts.data

import android.content.Context
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import org.json.JSONArray

object AlertStore {
    private const val PREFS_NAME = "kiko_alert_history"
    private const val KEY_ALERTS = "alerts_json"
    private const val MAX_HISTORY = 100

    private var initialized = false

    private val _alerts = MutableStateFlow<List<AlertItem>>(emptyList())
    val alerts: StateFlow<List<AlertItem>> = _alerts.asStateFlow()

    private val _connectionState = MutableStateFlow(ConnectionState.DISCONNECTED)
    val connectionState: StateFlow<ConnectionState> = _connectionState.asStateFlow()

    private val _serviceRunning = MutableStateFlow(false)
    val serviceRunning: StateFlow<Boolean> = _serviceRunning.asStateFlow()

    private val _connectedHost = MutableStateFlow("")
    val connectedHost: StateFlow<String> = _connectedHost.asStateFlow()

    private val _lastError = MutableStateFlow("")
    val lastError: StateFlow<String> = _lastError.asStateFlow()

    @Synchronized
    fun ensureLoaded(context: Context) {
        if (initialized) return
        initialized = true
        val raw = context.applicationContext
            .getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getString(KEY_ALERTS, null) ?: return
        runCatching {
            val arr = JSONArray(raw)
            val parsed = buildList {
                for (i in 0 until arr.length()) {
                    add(AlertItem.fromJson(arr.getJSONObject(i)))
                }
            }
            _alerts.value = parsed
        }
    }

    fun addAlert(context: Context, item: AlertItem): Boolean {
        ensureLoaded(context)
        var added = false
        _alerts.update { current ->
            if (current.any { it.id == item.id }) {
                current
            } else {
                added = true
                (listOf(item) + current).take(MAX_HISTORY)
            }
        }
        if (added) {
            persist(context, _alerts.value)
        }
        return added
    }

    fun clearAlerts(context: Context) {
        _alerts.value = emptyList()
        persist(context, emptyList())
    }

    fun setConnectionState(state: ConnectionState, hostLabel: String = "", error: String = "") {
        _connectionState.value = state
        if (hostLabel.isNotBlank()) _connectedHost.value = hostLabel
        _lastError.value = error
    }

    fun setServiceRunning(running: Boolean) {
        _serviceRunning.value = running
    }

    private fun persist(context: Context, items: List<AlertItem>) {
        val arr = JSONArray()
        items.forEach { arr.put(it.toJson()) }
        context.applicationContext
            .getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putString(KEY_ALERTS, arr.toString())
            .apply()
    }
}

