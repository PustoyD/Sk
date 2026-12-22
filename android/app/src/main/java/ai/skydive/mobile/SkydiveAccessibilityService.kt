package ai.skydive.mobile

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.annotation.SuppressLint
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.Path
import android.os.Build
import android.os.SystemClock
import android.view.Display
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import androidx.annotation.RequiresApi
import kotlinx.coroutines.delay
import kotlinx.coroutines.suspendCancellableCoroutine
import java.io.ByteArrayOutputStream
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import kotlin.coroutines.resume

/**
 * Сервис доступности: «глаза и руки» агента. Пользователь включает его вручную в настройках Android.
 * Не предназначен для скрытого наблюдения или обхода защит приложений: пароли не читаются,
 * защищённые окна (FLAG_SECURE) не снимаются, а каждое действие исполняется только после
 * подтверждения пользователя в [AgentRuntime].
 */
class SkydiveAccessibilityService : AccessibilityService() {

    /** Результат попытки снять скриншот. */
    sealed interface Shot {
        class Ok(val jpeg: ByteArray) : Shot
        /** Окно защищено от снимков (банк, менеджер паролей…): экран агенту не отправляется. */
        data object Secure : Shot
        data object Unavailable : Shot
    }

    private sealed interface Raw {
        class Image(val jpeg: ByteArray) : Raw
        class Error(val code: Int) : Raw
    }

    @Volatile
    private var lastChangeAt = 0L

    private val shotExecutor: ExecutorService = Executors.newSingleThreadExecutor()

    companion object {
        /** Живой экземпляр, пока сервис включён. null — пользователь не включил (или система остановила) сервис. */
        @Volatile
        var instance: SkydiveAccessibilityService? = null
            private set

        private const val JPEG_QUALITY = 70
        private const val SHOT_RETRY_DELAY_MS = 450L
    }

    override fun onServiceConnected() {
        super.onServiceConnected()
        instance = this
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        // Содержимое событий не сохраняется и не передаётся: нужен только момент последнего изменения UI.
        when (event?.eventType) {
            AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED,
            AccessibilityEvent.TYPE_WINDOW_CONTENT_CHANGED -> lastChangeAt = SystemClock.uptimeMillis()
        }
    }

    override fun onInterrupt() = Unit

    override fun onUnbind(intent: Intent?): Boolean {
        release()
        return super.onUnbind(intent)
    }

    override fun onDestroy() {
        release()
        super.onDestroy()
    }

    private fun release() {
        if (instance === this) instance = null
        AgentRuntime.onServiceLost() // отключили сервис — агент останавливается
        shotExecutor.shutdown()
    }

    // ------------------------------------------------------------------ наблюдение
    /** Снимок интерфейса активного окна; null, если окно недоступно (например, идёт переход между экранами). */
    fun snapshot(width: Int, height: Int): UiSnapshot? {
        val root = rootInActiveWindow ?: return null
        return UiSnapshot.capture(root, width, height)
    }

    fun focusedInput(): AccessibilityNodeInfo? = findFocus(AccessibilityNodeInfo.FOCUS_INPUT)

    /**
     * Ждёт, пока интерфейс «успокоится»: не меньше [minMs], затем до первой паузы без изменений
     * длиной [quietMs], но не дольше [timeoutMs]. Так следующее наблюдение не снимается посреди анимации.
     */
    suspend fun awaitSettled(minMs: Int = 250, quietMs: Int = 200, timeoutMs: Int = 3000) {
        val start = SystemClock.uptimeMillis()
        delay(minMs.toLong())
        while (SystemClock.uptimeMillis() - start < timeoutMs) {
            if (SystemClock.uptimeMillis() - lastChangeAt >= quietMs) return
            delay(50)
        }
    }

    // ------------------------------------------------------------------ жесты и системные кнопки
    fun back(): Boolean = performGlobalAction(GLOBAL_ACTION_BACK)

    fun home(): Boolean = performGlobalAction(GLOBAL_ACTION_HOME)

    suspend fun tapAt(x: Float, y: Float): Boolean =
        gesture(Path().apply { moveTo(x, y) }, 80)

    suspend fun swipe(x1: Float, y1: Float, x2: Float, y2: Float, durationMs: Long): Boolean =
        gesture(Path().apply { moveTo(x1, y1); lineTo(x2, y2) }, durationMs.coerceIn(50, 3000))

    private suspend fun gesture(path: Path, durationMs: Long): Boolean = suspendCancellableCoroutine { cont ->
        val description = GestureDescription.Builder()
            .addStroke(GestureDescription.StrokeDescription(path, 0, durationMs))
            .build()
        val callback = object : GestureResultCallback() {
            override fun onCompleted(gestureDescription: GestureDescription?) {
                if (cont.isActive) cont.resume(true)
            }

            override fun onCancelled(gestureDescription: GestureDescription?) {
                if (cont.isActive) cont.resume(false)
            }
        }
        if (!dispatchGesture(description, callback, null) && cont.isActive) cont.resume(false)
    }

    // ------------------------------------------------------------------ скриншот
    /**
     * Скриншот через API сервиса доступности (Android 11+, отдельное разрешение MediaProjection не нужно).
     * Размер не уменьшается: координаты на снимке должны совпадать с координатами дерева интерфейса.
     * На Android 8–10 возвращает [Shot.Unavailable] — агент работает только по дереву интерфейса.
     */
    @SuppressLint("NewApi")
    suspend fun screenshotJpeg(): Shot {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) return Shot.Unavailable
        var raw = takeScreenshotOnce()
        if (raw is Raw.Error && raw.code == ERROR_TAKE_SCREENSHOT_INTERVAL_TIME_SHORT) {
            delay(SHOT_RETRY_DELAY_MS) // система не даёт снимать чаще раза в ~третью долю секунды
            raw = takeScreenshotOnce()
        }
        return when (raw) {
            is Raw.Image -> Shot.Ok(raw.jpeg)
            is Raw.Error ->
                if (Build.VERSION.SDK_INT >= 34 && raw.code == ERROR_TAKE_SCREENSHOT_SECURE_WINDOW) Shot.Secure
                else Shot.Unavailable
        }
    }

    @RequiresApi(Build.VERSION_CODES.R)
    private suspend fun takeScreenshotOnce(): Raw = suspendCancellableCoroutine { cont ->
        val callback = object : TakeScreenshotCallback {
            override fun onSuccess(screenshot: ScreenshotResult) {
                val jpeg = try {
                    encodeJpeg(screenshot)
                } catch (e: Exception) {
                    null
                } finally {
                    screenshot.hardwareBuffer.close()
                }
                if (cont.isActive) cont.resume(if (jpeg != null) Raw.Image(jpeg) else Raw.Error(-1))
            }

            override fun onFailure(errorCode: Int) {
                if (cont.isActive) cont.resume(Raw.Error(errorCode))
            }
        }
        try {
            takeScreenshot(Display.DEFAULT_DISPLAY, shotExecutor, callback)
        } catch (e: Exception) { // например, executor уже остановлен вместе с сервисом
            if (cont.isActive) cont.resume(Raw.Error(-1))
        }
    }

    @RequiresApi(Build.VERSION_CODES.R)
    private fun encodeJpeg(screenshot: ScreenshotResult): ByteArray? {
        val hardware = Bitmap.wrapHardwareBuffer(screenshot.hardwareBuffer, screenshot.colorSpace) ?: return null
        val software = hardware.copy(Bitmap.Config.ARGB_8888, false)
        hardware.recycle()
        if (software == null) return null
        return try {
            ByteArrayOutputStream().use { out ->
                software.compress(Bitmap.CompressFormat.JPEG, JPEG_QUALITY, out)
                out.toByteArray()
            }
        } finally {
            software.recycle()
        }
    }
}
