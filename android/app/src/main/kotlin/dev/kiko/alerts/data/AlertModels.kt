// AlertModels.kt - Data models and org.json codec for mirrored PC alerts and connection settings
// Implementation details:
// Maps JSON alert payloads emitted by tools/mobile_bridge.py directly onto immutable Kotlin models
// without adding extra serialization dependencies.

package dev.kiko.alerts.data

import org.json.JSONArray
import org.json.JSONObject

enum class AlertFilter(val label: String) {
    ALL("All"),
    SECURITY("Security"),
    THERMAL("Thermal"),
}

enum class ConnectionState(val label: String) {
    DISCONNECTED("Disconnected"),
    CONNECTING("Connecting"),
    CONNECTED("Connected"),
    RECONNECTING("Reconnecting"),
    AUTH_FAILED("Auth Failed"),
}

data class BridgeSettings(
    val host: String = "",
    val port: Int = 8765,
    val token: String = "",
) {
    val isConfigured: Boolean
        get() = host.isNotBlank() && token.isNotBlank() && port in 1..65535

    fun wsUrl(): String {
        val cleanHost = host.trim()
            .removePrefix("ws://")
            .removePrefix("wss://")
            .removePrefix("http://")
            .removePrefix("https://")
            .trimEnd('/')
        return "ws://$cleanHost:$port"
    }
}

data class AlertItem(
    val id: String,
    val category: String,
    val severity: String,
    val title: String,
    val body: String,
    val component: String = "",
    val pid: Int = 0,
    val path: String = "",
    val cmdline: String = "",
    val reasons: List<String> = emptyList(),
    val signature: String = "",
    val timestamp: String = "",
) {
    val isSecurity: Boolean get() = category.equals("security", ignoreCase = true)
    val isHigh: Boolean get() = severity.equals("HIGH", ignoreCase = true)

    fun toJson(): JSONObject {
        val reasonsArr = JSONArray()
        reasons.forEach { reasonsArr.put(it) }
        return JSONObject()
            .put("id", id)
            .put("category", category)
            .put("severity", severity)
            .put("title", title)
            .put("body", body)
            .put("component", component)
            .put("pid", pid)
            .put("path", path)
            .put("cmdline", cmdline)
            .put("reasons", reasonsArr)
            .put("signature", signature)
            .put("timestamp", timestamp)
    }

    companion object {
        fun fromJson(obj: JSONObject): AlertItem {
            val reasonsArr = obj.optJSONArray("reasons")
            val reasonsList = buildList {
                if (reasonsArr != null) {
                    for (i in 0 until reasonsArr.length()) {
                        val value = reasonsArr.optString(i)
                        if (value.isNotBlank()) add(value)
                    }
                }
            }
            return AlertItem(
                id = obj.optString("id", "ALERT-${System.currentTimeMillis()}"),
                category = obj.optString("category", "security"),
                severity = obj.optString("severity", "MEDIUM"),
                title = obj.optString("title", "Kiko Alert"),
                body = obj.optString("body", ""),
                component = obj.optString("component", ""),
                pid = obj.optInt("pid", 0),
                path = obj.optString("path", ""),
                cmdline = obj.optString("cmdline", ""),
                reasons = reasonsList,
                signature = obj.optString("signature", ""),
                timestamp = obj.optString("timestamp", ""),
            )
        }
    }
}

