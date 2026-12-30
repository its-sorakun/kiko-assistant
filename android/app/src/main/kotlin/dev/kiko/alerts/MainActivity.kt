// MainActivity.kt - Edge-to-edge host activity for Kiko Alerts
// Implementation details:
// Initializes AlertStore and Android notification channels on boot, requests POST_NOTIFICATIONS
// runtime permission on Android 13+, auto-starts KikoBridgeService when pairing settings exist,
// and mounts MainNavigation inside KikoAlertsTheme (Material 3 Expressive + dynamic color).

package dev.kiko.alerts

import android.Manifest
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import dev.kiko.alerts.data.AlertStore
import dev.kiko.alerts.data.SettingsStore
import dev.kiko.alerts.notifications.AlertNotifier
import dev.kiko.alerts.service.KikoBridgeService
import dev.kiko.alerts.ui.theme.KikoAlertsTheme

class MainActivity : ComponentActivity() {

    private val requestNotificationPermission =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { /* Handled gracefully by AlertNotifier */ }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        AlertStore.ensureLoaded(this)
        AlertNotifier.ensureChannels(this)

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            val granted = ContextCompat.checkSelfPermission(
                this,
                Manifest.permission.POST_NOTIFICATIONS,
            ) == PackageManager.PERMISSION_GRANTED
            if (!granted) {
                requestNotificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
            }
        }

        if (SettingsStore.load(this).isConfigured && !AlertStore.serviceRunning.value) {
            KikoBridgeService.start(this)
        }

        enableEdgeToEdge()
        setContent {
            KikoAlertsTheme {
                MainNavigation()
            }
        }
    }
}
