package com.centripump.phm

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.provider.MediaStore
import android.view.ViewGroup
import android.webkit.CookieManager
import android.webkit.PermissionRequest
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import java.io.ByteArrayInputStream
import java.io.File

/**
 * CentriPump-PHM 轻量级原生安卓壳：承载本地资产 WebView、相机/相册文件桥与系统栏/返回手势联动。
 */
class MainActivity : ComponentActivity() {
    private lateinit var rootContainer: FrameLayout
    private lateinit var webView: WebView

    private var filePathCallback: ValueCallback<Array<Uri>>? = null
    private var pendingCameraUri: Uri? = null
    private var pendingAcceptTypes: Array<String> = arrayOf("image/*")
    private var pendingWebPermissionRequest: PermissionRequest? = null

    private val fileChooserLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        val callback = filePathCallback
        filePathCallback = null
        val cameraUri = pendingCameraUri
        pendingCameraUri = null
        if (callback == null) return@registerForActivityResult

        if (result.resultCode != Activity.RESULT_OK) {
            callback.onReceiveValue(null)
            return@registerForActivityResult
        }

        val data = result.data
        val uris = mutableListOf<Uri>()
        val clipData = data?.clipData
        if (clipData != null) {
            for (i in 0 until clipData.itemCount) {
                clipData.getItemAt(i).uri?.let { uris.add(it) }
            }
        } else if (data?.data != null) {
            uris.add(data.data!!)
        } else if (cameraUri != null) {
            uris.add(cameraUri)
        }
        callback.onReceiveValue(if (uris.isNotEmpty()) uris.toTypedArray() else null)
    }

    private val cameraPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) {
        launchImageChooser(includeCamera = it)
    }

    private val webCameraPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        val req = pendingWebPermissionRequest
        pendingWebPermissionRequest = null
        if (req != null) {
            if (granted) req.grant(req.resources) else req.deny()
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        rootContainer = FrameLayout(this).apply {
            setBackgroundColor(Color.parseColor("#F8F7F4"))
            layoutParams = ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT,
            )
        }

        webView = WebView(this).apply {
            layoutParams = FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT,
            )
        }
        rootContainer.addView(webView)
        setContentView(rootContainer)

        ViewCompat.setOnApplyWindowInsetsListener(rootContainer) { view, insets ->
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.ime())
            view.setPadding(bars.left, bars.top, bars.right, bars.bottom)
            insets
        }

        configureWebView()
        registerBackHandler()

        if (savedInstanceState != null) {
            webView.restoreState(savedInstanceState)
        } else {
            webView.loadUrl(buildStartUrl(intent))
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        val url = buildStartUrl(intent)
        if (url.contains("#k=")) {
            webView.loadUrl(url)
        }
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        webView.saveState(outState)
    }

    private fun buildStartUrl(intent: Intent?): String {
        val data = intent?.data
        if (data != null && data.scheme == "centripump" && data.host == "pair") {
            val key = data.getQueryParameter("k")?.trim().orEmpty()
            val origin = data.getQueryParameter("o")?.trim().orEmpty()
            val parts = mutableListOf<String>()
            if (key.isNotEmpty()) parts.add("k=${Uri.encode(key)}")
            if (origin.isNotEmpty()) parts.add("o=${Uri.encode(origin)}")
            if (parts.isNotEmpty()) {
                return "http://localhost/index.html#${parts.joinToString("&")}"
            }
        }
        return "http://localhost/index.html"
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun configureWebView() {
        val settings = webView.settings
        settings.javaScriptEnabled = true
        settings.domStorageEnabled = true
        settings.databaseEnabled = true
        settings.mixedContentMode = WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
        settings.allowFileAccess = false
        settings.allowContentAccess = true
        settings.mediaPlaybackRequiresUserGesture = false

        val cookieManager = CookieManager.getInstance()
        cookieManager.setAcceptCookie(true)
        cookieManager.setAcceptThirdPartyCookies(webView, true)

        webView.addJavascriptInterface(NativeBridge(this, rootContainer), "CentriPumpNative")

        webView.webViewClient = object : WebViewClient() {
            override fun shouldInterceptRequest(
                view: WebView?,
                request: WebResourceRequest?
            ): WebResourceResponse? {
                val uri = request?.url ?: return null
                if (uri.scheme == "http" && uri.host == "localhost" && (uri.port == -1 || uri.port == 80)) {
                    return serveLocalAsset(uri.path ?: "/")
                }
                return null
            }
        }

        webView.webChromeClient = object : WebChromeClient() {
            override fun onPermissionRequest(request: PermissionRequest?) {
                val req = request ?: return
                val resources = req.resources ?: emptyArray()
                if (resources.contains(PermissionRequest.RESOURCE_VIDEO_CAPTURE)) {
                    val hasCamera = ContextCompat.checkSelfPermission(
                        this@MainActivity,
                        Manifest.permission.CAMERA
                    ) == PackageManager.PERMISSION_GRANTED
                    runOnUiThread {
                        if (hasCamera) {
                            req.grant(resources)
                        } else {
                            pendingWebPermissionRequest?.deny()
                            pendingWebPermissionRequest = req
                            webCameraPermissionLauncher.launch(Manifest.permission.CAMERA)
                        }
                    }
                } else {
                    req.deny()
                }
            }

            override fun onShowFileChooser(
                webView: WebView?,
                filePathCallback: ValueCallback<Array<Uri>>?,
                fileChooserParams: FileChooserParams?
            ): Boolean {
                this@MainActivity.filePathCallback?.onReceiveValue(null)
                this@MainActivity.filePathCallback = filePathCallback
                pendingAcceptTypes = fileChooserParams?.acceptTypes
                    ?.filter { it.isNotBlank() }
                    ?.toTypedArray()
                    ?: arrayOf("image/*")

                val hasCamera = ContextCompat.checkSelfPermission(
                    this@MainActivity,
                    Manifest.permission.CAMERA
                ) == PackageManager.PERMISSION_GRANTED
                if (hasCamera) {
                    launchImageChooser(includeCamera = true)
                } else {
                    cameraPermissionLauncher.launch(Manifest.permission.CAMERA)
                }
                return true
            }
        }
    }

    private fun normalizeAcceptMimeTypes(raw: Array<String>?): Array<String> {
        val mapped = linkedSetOf<String>()
        raw?.forEach { token ->
            val item = token.trim().lowercase()
            when {
                item.isEmpty() -> Unit
                item == ".txt" || item == ".log" || item == ".md" -> mapped.add("text/plain")
                item == ".csv" -> {
                    mapped.add("text/csv")
                    mapped.add("text/comma-separated-values")
                }
                item == ".json" -> mapped.add("application/json")
                item.contains("/") -> mapped.add(item)
            }
        }
        if (mapped.isEmpty()) {
            mapped.add("image/*")
        }
        return mapped.toTypedArray()
    }

    private fun launchImageChooser(includeCamera: Boolean) {
        val normalized = normalizeAcceptMimeTypes(pendingAcceptTypes)
        val hasNonImage = normalized.any { !it.startsWith("image/") }
        val galleryIntent = Intent(Intent.ACTION_GET_CONTENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = if (hasNonImage) "*/*" else "image/*"
            putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
            if (normalized.isNotEmpty()) {
                putExtra(Intent.EXTRA_MIME_TYPES, normalized)
            }
        }

        val extraIntents = mutableListOf<Intent>()
        if (includeCamera) {
            runCatching {
                val dir = File(cacheDir, "camera_captures").apply { mkdirs() }
                val photoFile = File.createTempFile("pump_", ".jpg", dir)
                val photoUri = FileProvider.getUriForFile(
                    this,
                    "${applicationContext.packageName}.fileprovider",
                    photoFile
                )
                pendingCameraUri = photoUri
                val captureIntent = Intent(MediaStore.ACTION_IMAGE_CAPTURE).apply {
                    putExtra(MediaStore.EXTRA_OUTPUT, photoUri)
                    addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION or Intent.FLAG_GRANT_READ_URI_PERMISSION)
                }
                extraIntents.add(captureIntent)
            }.onFailure {
                pendingCameraUri = null
            }
        }

        val chooser = Intent(Intent.ACTION_CHOOSER).apply {
            putExtra(Intent.EXTRA_INTENT, galleryIntent)
            putExtra(Intent.EXTRA_TITLE, if (hasNonImage) "选择照片或文件" else "选择或拍摄现场照片")
            if (extraIntents.isNotEmpty()) {
                putExtra(Intent.EXTRA_INITIAL_INTENTS, extraIntents.toTypedArray())
            }
        }

        runCatching {
            fileChooserLauncher.launch(chooser)
        }.onFailure {
            pendingCameraUri = null
            filePathCallback?.onReceiveValue(null)
            filePathCallback = null
        }
    }

    private fun serveLocalAsset(rawPath: String): WebResourceResponse {
        val normalized = when (rawPath) {
            "", "/" -> "index.html"
            else -> rawPath.trimStart('/')
        }
        val assetPath = "web/$normalized"
        val mime = when {
            normalized.endsWith(".html") -> "text/html"
            normalized.endsWith(".js") -> "application/javascript"
            normalized.endsWith(".css") -> "text/css"
            normalized.endsWith(".json") -> "application/json"
            normalized.endsWith(".svg") -> "image/svg+xml"
            normalized.endsWith(".png") -> "image/png"
            else -> "application/octet-stream"
        }
        return runCatching {
            val stream = assets.open(assetPath)
            WebResourceResponse(mime, "UTF-8", stream)
        }.getOrElse {
            WebResourceResponse(
                "text/plain",
                "UTF-8",
                404,
                "Not Found",
                mapOf("Cache-Control" to "no-store"),
                ByteArrayInputStream(ByteArray(0))
            )
        }
    }

    private fun registerBackHandler() {
        onBackPressedDispatcher.addCallback(
            this,
            object : OnBackPressedCallback(true) {
                override fun handleOnBackPressed() {
                    webView.evaluateJavascript(
                        "(function(){return window.__phmHandleBack ? !!window.__phmHandleBack() : false;})()"
                    ) { result ->
                        if (result != "true") {
                            isEnabled = false
                            onBackPressedDispatcher.onBackPressed()
                            isEnabled = true
                        }
                    }
                }
            }
        )
    }

    override fun onDestroy() {
        filePathCallback?.onReceiveValue(null)
        filePathCallback = null
        pendingWebPermissionRequest?.deny()
        pendingWebPermissionRequest = null
        super.onDestroy()
    }
}
