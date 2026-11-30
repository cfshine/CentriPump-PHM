package com.centripump.phm

import android.app.Activity
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.graphics.Color
import android.view.View
import android.webkit.JavascriptInterface
import androidx.core.view.WindowInsetsControllerCompat

/**
 * 暴露给前端 WebView 的原生能力桥接（局域网发现、剪贴板回退与系统栏配色联动）。
 */
class NativeBridge(
    private val activity: Activity,
    private val rootView: View,
) {
    @JavascriptInterface
    fun isAndroidShell(): Boolean = true

    @JavascriptInterface
    fun getDeviceSubnetPrefix(): String = LanDiscoveryClient.detectLocalSubnetPrefix()

    @JavascriptInterface
    fun discoverLanServer(secretKey: String): String = LanDiscoveryClient.discover(secretKey)

    @JavascriptInterface
    fun copyText(text: String): Boolean {
        val value = text.trim()
        if (value.isEmpty()) return false
        var ok = false
        activity.runOnUiThread {
            runCatching {
                val cm = activity.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                cm.setPrimaryClip(ClipData.newPlainText("CentriPump", value))
                ok = true
            }
        }
        return true
    }

    @JavascriptInterface
    fun syncSystemBars(hexColor: String, isDark: Boolean) {
        val parsedColor = runCatching { Color.parseColor(hexColor) }.getOrNull() ?: return
        activity.runOnUiThread {
            rootView.setBackgroundColor(parsedColor)
            val window = activity.window
            @Suppress("DEPRECATION")
            run {
                window.statusBarColor = parsedColor
                window.navigationBarColor = parsedColor
            }
            val controller = WindowInsetsControllerCompat(window, window.decorView)
            controller.isAppearanceLightStatusBars = !isDark
            controller.isAppearanceLightNavigationBars = !isDark
        }
    }
}
