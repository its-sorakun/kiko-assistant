// AlertsScreen.kt - Material 3 Expressive live alert feed and service status screen
// Implementation details:
// Uses dynamic wallpaper-derived colorScheme roles exclusively (zero hardcoded brand colors):
// error for HIGH security, tertiary for MEDIUM security, secondary for Thermal warnings, and
// primary for active connection status. Employs connected ToggleButton filter shapes and
// animateItem()/AnimatedVisibility powered by MotionScheme.expressive().

@file:OptIn(ExperimentalMaterial3ExpressiveApi::class, ExperimentalMaterial3Api::class)

package dev.kiko.alerts.ui.alerts

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.animateColorAsState
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.ButtonGroupDefaults
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ElevatedCard
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExperimentalMaterial3ExpressiveApi
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.ToggleButton
import androidx.compose.material3.ToggleButtonDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.kiko.alerts.R
import dev.kiko.alerts.data.AlertFilter
import dev.kiko.alerts.data.AlertItem
import dev.kiko.alerts.data.ConnectionState

@Composable
fun AlertsScreen(
    alerts: List<AlertItem>,
    connectionState: ConnectionState,
    serviceRunning: Boolean,
    connectedHost: String,
    lastError: String,
    onToggleService: () -> Unit,
    onClearAlerts: () -> Unit,
    onOpenConnect: () -> Unit,
    contentPadding: PaddingValues,
) {
    var selectedFilter by remember { mutableStateOf(AlertFilter.ALL) }
    val filtered = remember(alerts, selectedFilter) {
        when (selectedFilter) {
            AlertFilter.ALL -> alerts
            AlertFilter.SECURITY -> alerts.filter { it.isSecurity }
            AlertFilter.THERMAL -> alerts.filter { !it.isSecurity }
        }
    }

    LazyColumn(
        modifier = Modifier
            .fillMaxSize()
            .padding(horizontal = 16.dp),
        contentPadding = PaddingValues(
            top = contentPadding.calculateTopPadding() + 12.dp,
            bottom = contentPadding.calculateBottomPadding() + 104.dp,
        ),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item(key = "header") {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column {
                    Text(
                        text = "Kiko Alerts",
                        style = MaterialTheme.typography.displaySmall,
                        fontWeight = FontWeight.SemiBold,
                        color = MaterialTheme.colorScheme.onSurface,
                    )
                    Text(
                        text = "Mirrored PC thermal & security feed",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                if (alerts.isNotEmpty()) {
                    IconButton(onClick = onClearAlerts) {
                        Icon(
                            painter = painterResource(R.drawable.ic_delete),
                            contentDescription = "Clear alerts",
                            tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
        }

        item(key = "status_card") {
            ConnectionHeroCard(
                connectionState = connectionState,
                serviceRunning = serviceRunning,
                connectedHost = connectedHost,
                lastError = lastError,
                onToggleService = onToggleService,
                onOpenConnect = onOpenConnect,
            )
        }

        item(key = "filters") {
            val options = AlertFilter.entries
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(ButtonGroupDefaults.ConnectedSpaceBetween),
            ) {
                options.forEachIndexed { index, filter ->
                    val count = when (filter) {
                        AlertFilter.ALL -> alerts.size
                        AlertFilter.SECURITY -> alerts.count { it.isSecurity }
                        AlertFilter.THERMAL -> alerts.count { !it.isSecurity }
                    }
                    ToggleButton(
                        checked = selectedFilter == filter,
                        onCheckedChange = { selectedFilter = filter },
                        shapes = when (index) {
                            0 -> ButtonGroupDefaults.connectedLeadingButtonShapes()
                            options.lastIndex -> ButtonGroupDefaults.connectedTrailingButtonShapes()
                            else -> ButtonGroupDefaults.connectedMiddleButtonShapes()
                        },
                        colors = ToggleButtonDefaults.toggleButtonColors(),
                        modifier = Modifier.weight(1f),
                    ) {
                        Text(
                            text = if (count > 0) "${filter.label} ($count)" else filter.label,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
            }
        }

        if (filtered.isEmpty()) {
            item(key = "empty") {
                ElevatedCard(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(top = 8.dp),
                    shape = RoundedCornerShape(24.dp),
                    colors = CardDefaults.elevatedCardColors(
                        containerColor = MaterialTheme.colorScheme.surfaceContainerLow,
                    ),
                ) {
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(vertical = 36.dp, horizontal = 24.dp),
                        horizontalAlignment = Alignment.CenterHorizontally,
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Box(
                            modifier = Modifier
                                .size(56.dp)
                                .clip(CircleShape)
                                .background(MaterialTheme.colorScheme.primaryContainer),
                            contentAlignment = Alignment.Center,
                        ) {
                            Icon(
                                painter = painterResource(
                                    if (selectedFilter == AlertFilter.THERMAL) R.drawable.ic_thermostat
                                    else R.drawable.ic_shield,
                                ),
                                contentDescription = null,
                                tint = MaterialTheme.colorScheme.onPrimaryContainer,
                                modifier = Modifier.size(28.dp),
                            )
                        }
                        Spacer(modifier = Modifier.height(4.dp))
                        Text(
                            text = if (selectedFilter == AlertFilter.ALL) "All quiet on your PC" else "No ${selectedFilter.label.lowercase()} alerts",
                            style = MaterialTheme.typography.titleMedium,
                            fontWeight = FontWeight.SemiBold,
                        )
                        Text(
                            text = if (connectionState == ConnectionState.CONNECTED) {
                                "Thermal and security GDI warnings will appear here immediately."
                            } else {
                                "Pair with your PC in Connect and start the listener service."
                            },
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
        } else {
            items(filtered, key = { it.id }) { alert ->
                AlertCard(
                    item = alert,
                    modifier = Modifier.animateItem(),
                )
            }
        }
    }
}

@Composable
private fun ConnectionHeroCard(
    connectionState: ConnectionState,
    serviceRunning: Boolean,
    connectedHost: String,
    lastError: String,
    onToggleService: () -> Unit,
    onOpenConnect: () -> Unit,
) {
    val colorScheme = MaterialTheme.colorScheme
    val containerTarget = when (connectionState) {
        ConnectionState.CONNECTED -> colorScheme.primaryContainer
        ConnectionState.AUTH_FAILED -> colorScheme.errorContainer
        ConnectionState.RECONNECTING, ConnectionState.CONNECTING -> colorScheme.secondaryContainer
        ConnectionState.DISCONNECTED -> colorScheme.surfaceContainerHigh
    }
    val onContainerTarget = when (connectionState) {
        ConnectionState.CONNECTED -> colorScheme.onPrimaryContainer
        ConnectionState.AUTH_FAILED -> colorScheme.onErrorContainer
        ConnectionState.RECONNECTING, ConnectionState.CONNECTING -> colorScheme.onSecondaryContainer
        ConnectionState.DISCONNECTED -> colorScheme.onSurface
    }
    val dotTarget = when (connectionState) {
        ConnectionState.CONNECTED -> colorScheme.primary
        ConnectionState.AUTH_FAILED -> colorScheme.error
        ConnectionState.RECONNECTING, ConnectionState.CONNECTING -> colorScheme.tertiary
        ConnectionState.DISCONNECTED -> colorScheme.outline
    }

    val containerColor by animateColorAsState(containerTarget, label = "hero_bg")
    val contentColor by animateColorAsState(onContainerTarget, label = "hero_fg")
    val dotColor by animateColorAsState(dotTarget, label = "hero_dot")

    Surface(
        modifier = Modifier
            .fillMaxWidth()
            .clickable { onOpenConnect() },
        shape = RoundedCornerShape(28.dp),
        color = containerColor,
        contentColor = contentColor,
        tonalElevation = 2.dp,
    ) {
        Column(
            modifier = Modifier.padding(20.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                    modifier = Modifier.weight(1f),
                ) {
                    Box(
                        modifier = Modifier
                            .size(12.dp)
                            .clip(CircleShape)
                            .background(dotColor),
                    )
                    Column {
                        Text(
                            text = connectionState.label,
                            style = MaterialTheme.typography.titleLarge,
                            fontWeight = FontWeight.SemiBold,
                        )
                        Text(
                            text = connectedHost.ifBlank { "Tap to configure PC host & token" },
                            style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            color = contentColor.copy(alpha = 0.8f),
                        )
                    }
                }
                FilledTonalButton(onClick = onToggleService) {
                    Text(if (serviceRunning) "Stop" else "Start")
                }
            }

            if (lastError.isNotBlank() && connectionState != ConnectionState.CONNECTED) {
                Text(
                    text = lastError,
                    style = MaterialTheme.typography.bodySmall,
                    color = contentColor.copy(alpha = 0.88f),
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
    }
}

@Composable
private fun AlertCard(
    item: AlertItem,
    modifier: Modifier = Modifier,
) {
    var expanded by remember { mutableStateOf(false) }
    val cs = MaterialTheme.colorScheme

    val accentColor: Color
    val badgeBg: Color
    val badgeFg: Color
    val iconRes: Int
    val badgeLabel: String

    when {
        item.isSecurity && item.isHigh -> {
            accentColor = cs.error
            badgeBg = cs.errorContainer
            badgeFg = cs.onErrorContainer
            iconRes = R.drawable.ic_shield
            badgeLabel = "HIGH"
        }
        item.isSecurity -> {
            accentColor = cs.tertiary
            badgeBg = cs.tertiaryContainer
            badgeFg = cs.onTertiaryContainer
            iconRes = R.drawable.ic_shield
            badgeLabel = item.severity.uppercase()
        }
        else -> {
            accentColor = cs.secondary
            badgeBg = cs.secondaryContainer
            badgeFg = cs.onSecondaryContainer
            iconRes = R.drawable.ic_thermostat
            badgeLabel = item.component.ifBlank { "THERMAL" }.uppercase()
        }
    }

    val hasDetails = item.path.isNotBlank() || item.cmdline.isNotBlank() || item.reasons.size > 1 || item.signature.isNotBlank()

    Surface(
        modifier = modifier
            .fillMaxWidth()
            .clickable(enabled = hasDetails) { expanded = !expanded },
        shape = RoundedCornerShape(22.dp),
        color = cs.surfaceContainerHigh,
        tonalElevation = 1.dp,
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .height(IntrinsicSize.Min),
        ) {
            Box(
                modifier = Modifier
                    .width(6.dp)
                    .fillMaxHeight()
                    .background(accentColor),
            )
            Column(
                modifier = Modifier
                    .weight(1f)
                    .padding(horizontal = 16.dp, vertical = 14.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Surface(
                        shape = RoundedCornerShape(999.dp),
                        color = badgeBg,
                        contentColor = badgeFg,
                    ) {
                        Row(
                            modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(5.dp),
                        ) {
                            Icon(
                                painter = painterResource(iconRes),
                                contentDescription = null,
                                modifier = Modifier.size(14.dp),
                            )
                            Text(
                                text = badgeLabel,
                                style = MaterialTheme.typography.labelSmall,
                                fontWeight = FontWeight.Bold,
                            )
                        }
                    }

                    val timeTag = item.timestamp.substringAfter('T', item.timestamp).take(8)
                    Text(
                        text = timeTag,
                        style = MaterialTheme.typography.labelSmall.copy(fontFamily = FontFamily.Monospace),
                        color = cs.onSurfaceVariant,
                    )
                }

                Text(
                    text = item.title,
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                    color = cs.onSurface,
                )
                if (item.body.isNotBlank()) {
                    Text(
                        text = item.body,
                        style = MaterialTheme.typography.bodyMedium,
                        color = cs.onSurfaceVariant,
                    )
                }

                val metaParts = buildList {
                    add(item.id)
                    if (item.pid > 0) add("PID ${item.pid}")
                    if (item.signature.isNotBlank()) add(item.signature)
                }
                Text(
                    text = metaParts.joinToString(" · "),
                    style = MaterialTheme.typography.labelSmall.copy(fontFamily = FontFamily.Monospace),
                    color = cs.onSurfaceVariant.copy(alpha = 0.85f),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )

                AnimatedVisibility(visible = expanded && hasDetails) {
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(top = 4.dp),
                        verticalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        HorizontalDivider(color = cs.outlineVariant)
                        if (item.path.isNotBlank()) {
                            DetailRow("Path", item.path)
                        }
                        if (item.cmdline.isNotBlank()) {
                            DetailRow("Cmd", item.cmdline)
                        }
                        if (item.reasons.size > 1) {
                            DetailRow("Reasons", item.reasons.joinToString("\n• ", prefix = "• "))
                        }
                        if (item.isSecurity) {
                            Text(
                                text = "Respond in Kiko PC terminal to inspect, kill, allow, or ignore.",
                                style = MaterialTheme.typography.labelSmall,
                                color = accentColor,
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun DetailRow(label: String, value: String) {
    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
        Text(
            text = label,
            style = MaterialTheme.typography.labelSmall,
            fontWeight = FontWeight.SemiBold,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Text(
            text = value,
            style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
            color = MaterialTheme.colorScheme.onSurface,
        )
    }
}

