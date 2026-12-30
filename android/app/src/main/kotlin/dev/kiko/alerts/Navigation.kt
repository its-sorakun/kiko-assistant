// Navigation.kt - Root Compose scaffold using Material 3 Expressive HorizontalFloatingToolbar and Navigation 3
// Implementation details:
// Hosts AlertsRoute and ConnectRoute inside NavDisplay with a floating bottom toolbar synced to
// live AlertStore flows and KikoBridgeService lifecycle commands.

@file:OptIn(ExperimentalMaterial3ExpressiveApi::class)

package dev.kiko.alerts

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.ExperimentalMaterial3ExpressiveApi
import androidx.compose.material3.FloatingToolbarDefaults
import androidx.compose.material3.HorizontalFloatingToolbar
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.navigation3.runtime.entryProvider
import androidx.navigation3.runtime.rememberNavBackStack
import androidx.navigation3.ui.NavDisplay
import dev.kiko.alerts.data.AlertStore
import dev.kiko.alerts.data.SettingsStore
import dev.kiko.alerts.service.KikoBridgeService
import dev.kiko.alerts.ui.alerts.AlertsScreen
import dev.kiko.alerts.ui.settings.ConnectScreen

@Composable
fun MainNavigation() {
    val context = LocalContext.current
    val backStack = rememberNavBackStack(AlertsRoute)

    val alerts by AlertStore.alerts.collectAsStateWithLifecycle()
    val connectionState by AlertStore.connectionState.collectAsStateWithLifecycle()
    val serviceRunning by AlertStore.serviceRunning.collectAsStateWithLifecycle()
    val connectedHost by AlertStore.connectedHost.collectAsStateWithLifecycle()
    val lastError by AlertStore.lastError.collectAsStateWithLifecycle()
    var settings by remember { mutableStateOf(SettingsStore.load(context)) }

    val currentKey = backStack.lastOrNull() ?: AlertsRoute

    Scaffold(
        modifier = Modifier.fillMaxSize(),
        containerColor = MaterialTheme.colorScheme.surface,
    ) { innerPadding ->
        Box(modifier = Modifier.fillMaxSize()) {
            NavDisplay(
                backStack = backStack,
                onBack = {
                    if (backStack.size > 1) backStack.removeLastOrNull()
                },
                entryProvider = entryProvider {
                    entry<AlertsRoute> {
                        AlertsScreen(
                            alerts = alerts,
                            connectionState = connectionState,
                            serviceRunning = serviceRunning,
                            connectedHost = connectedHost,
                            lastError = lastError,
                            onToggleService = {
                                if (serviceRunning) KikoBridgeService.stop(context)
                                else KikoBridgeService.start(context)
                            },
                            onClearAlerts = { AlertStore.clearAlerts(context) },
                            onOpenConnect = {
                                if (currentKey != ConnectRoute) backStack.add(ConnectRoute)
                            },
                            contentPadding = innerPadding,
                        )
                    }
                    entry<ConnectRoute> {
                        ConnectScreen(
                            initialSettings = settings,
                            connectionState = connectionState,
                            onSaveAndConnect = { updated ->
                                SettingsStore.save(context, updated)
                                settings = updated
                                KikoBridgeService.start(context)
                                if (backStack.size > 1) backStack.removeLastOrNull()
                            },
                            onSendTestAlert = { KikoBridgeService.sendTest(context) },
                            contentPadding = innerPadding,
                        )
                    }
                },
            )

            HorizontalFloatingToolbar(
                expanded = true,
                floatingActionButton = {
                    FloatingToolbarDefaults.VibrantFloatingActionButton(
                        onClick = { KikoBridgeService.sendTest(context) },
                    ) {
                        Icon(
                            painter = painterResource(R.drawable.ic_bolt),
                            contentDescription = "Send test alert",
                        )
                    }
                },
                colors = FloatingToolbarDefaults.vibrantFloatingToolbarColors(),
                modifier = Modifier
                    .align(Alignment.BottomCenter)
                    .navigationBarsPadding()
                    .padding(bottom = 16.dp),
            ) {
                IconButton(
                    onClick = {
                        while (backStack.size > 1) backStack.removeLastOrNull()
                    },
                ) {
                    Icon(
                        painter = painterResource(R.drawable.ic_bell),
                        contentDescription = "Alerts",
                    )
                }
                IconButton(
                    onClick = {
                        if (currentKey != ConnectRoute) backStack.add(ConnectRoute)
                    },
                ) {
                    Icon(
                        painter = painterResource(R.drawable.ic_settings),
                        contentDescription = "Connect settings",
                    )
                }
            }
        }
    }
}
