// NavigationKeys.kt - Navigation 3 route keys for Kiko Alerts screens
// Implementation details:
// Serializable NavKey definitions consumed by Navigation.kt's NavDisplay back stack.

package dev.kiko.alerts

import androidx.navigation3.runtime.NavKey
import kotlinx.serialization.Serializable

@Serializable data object AlertsRoute : NavKey

@Serializable data object ConnectRoute : NavKey
