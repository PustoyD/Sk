package ai.skydive.mobile

import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.view.accessibility.AccessibilityNodeInfo
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay

/**
 * Исполняет ОДНО действие, которое backend уже проверил, а пользователь подтвердил.
 * Здесь вторая линия защиты: даже подтверждённый ввод в поле пароля не выполняется.
 *
 * Результат всегда возвращается как [ActionOutcome] — backend строит следующий шаг по нему.
 * В detail никогда не попадает введённый текст.
 */
class ActionExecutor(private val svc: SkydiveAccessibilityService) {

    private data class Res(val ok: Boolean, val detail: String? = null)

    suspend fun execute(action: AgentAction, snapshot: UiSnapshot?, screenWidth: Int, screenHeight: Int): ActionOutcome {
        return try {
            val result = when (action.kind) {
                "tap" -> tap(action, snapshot)
                "swipe" -> swipe(action, screenWidth, screenHeight)
                "scroll" -> scroll(action, snapshot, screenWidth, screenHeight)
                "type_text" -> typeText(action, snapshot)
                "open_app" -> openApp(action)
                "open_settings" -> openSettings(action)
                "back" -> Res(svc.back(), "back")
                "home" -> Res(svc.home(), "home")
                "wait" -> {
                    delay((action.durationMs ?: 1500).toLong().coerceIn(100, 5000))
                    Res(true)
                }
                else -> Res(false, "Неизвестный тип действия: ${action.kind}")
            }
            if (result.ok) svc.awaitSettled(minMs = if (action.kind == "open_app") 900 else 250)
            ActionOutcome(action.id, if (result.ok) "ok" else "failed", result.detail)
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            ActionOutcome(action.id, "failed", e.javaClass.simpleName)
        }
    }

    // ------------------------------------------------------------------ жесты и элементы
    private suspend fun tap(a: AgentAction, snapshot: UiSnapshot?): Res {
        val node = a.nodeId?.let { snapshot?.liveNode(it) }
        if (node != null && node.refresh() && clickThroughAncestors(node)) return Res(true, "click")

        val x = a.x
        val y = a.y
        if (x == null || y == null) return Res(false, "Нет координат для нажатия")
        return if (svc.tapAt(x.toFloat(), y.toFloat())) Res(true, "gesture") else Res(false, "Жест нажатия не выполнен")
    }

    /** Нажимает сам узел или ближайшего кликабельного предка (часто кликабелен контейнер, а не надпись). */
    private fun clickThroughAncestors(start: AccessibilityNodeInfo): Boolean {
        var current: AccessibilityNodeInfo? = start
        var depth = 0
        while (current != null && depth < 6) {
            if (current.isClickable && current.isEnabled) return current.performAction(AccessibilityNodeInfo.ACTION_CLICK)
            current = current.parent
            depth++
        }
        return false
    }

    private suspend fun swipe(a: AgentAction, screenWidth: Int, screenHeight: Int): Res {
        val x1 = a.x
        val y1 = a.y
        val x2 = a.x2
        val y2 = a.y2
        if (x1 == null || y1 == null || x2 == null || y2 == null) return Res(false, "Нет координат для свайпа")
        val duration = (a.durationMs ?: 300).toLong()
        val done = svc.swipe(
            clampX(x1, screenWidth), clampY(y1, screenHeight), clampX(x2, screenWidth), clampY(y2, screenHeight), duration,
        )
        return if (done) Res(true) else Res(false, "Жест свайпа не выполнен")
    }

    /** «Прокрутить вниз» = показать содержимое ниже = палец движется снизу вверх. */
    private suspend fun scroll(a: AgentAction, snapshot: UiSnapshot?, screenWidth: Int, screenHeight: Int): Res {
        val direction = a.direction ?: return Res(false, "Не указано направление прокрутки")
        val area = a.nodeId?.let { snapshot?.node(it)?.bounds }
        val cx = ((area?.centerX()) ?: a.x ?: (screenWidth / 2)).toFloat()
        val cy = ((area?.centerY()) ?: a.y ?: (screenHeight / 2)).toFloat()
        val halfSpanX = (if (area != null) area.width() * 0.35f else screenWidth * 0.35f)
        val halfSpanY = (if (area != null) area.height() * 0.35f else screenHeight * 0.30f)

        val (x1, y1, x2, y2) = when (direction) {
            "down" -> listOf(cx, cy + halfSpanY, cx, cy - halfSpanY)
            "up" -> listOf(cx, cy - halfSpanY, cx, cy + halfSpanY)
            "right" -> listOf(cx + halfSpanX, cy, cx - halfSpanX, cy)
            "left" -> listOf(cx - halfSpanX, cy, cx + halfSpanX, cy)
            else -> return Res(false, "Неизвестное направление: $direction")
        }
        val done = svc.swipe(
            x1.coerceIn(1f, (screenWidth - 1).toFloat()), y1.coerceIn(1f, (screenHeight - 1).toFloat()),
            x2.coerceIn(1f, (screenWidth - 1).toFloat()), y2.coerceIn(1f, (screenHeight - 1).toFloat()),
            350,
        )
        return if (done) Res(true) else Res(false, "Жест прокрутки не выполнен")
    }

    private fun typeText(a: AgentAction, snapshot: UiSnapshot?): Res {
        val text = a.text ?: return Res(false, "Нет текста для ввода")
        val target = a.nodeId?.let { snapshot?.liveNode(it) } ?: svc.focusedInput()
            ?: return Res(false, "Не найдено поле ввода")
        target.refresh()
        if (target.isPassword) return Res(false, "Поле пароля — ввод запрещён")

        val args = Bundle().apply {
            putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text)
        }
        var ok = target.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)
        if (!ok) { // некоторые поля принимают текст только после фокуса
            target.performAction(AccessibilityNodeInfo.ACTION_FOCUS)
            ok = target.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)
        }
        return if (ok) Res(true, "введено символов: ${text.length}") else Res(false, "Поле не приняло текст")
    }

    // ------------------------------------------------------------------ приложения и настройки
    private fun openApp(a: AgentAction): Res {
        val query = a.app?.trim().orEmpty()
        if (query.isEmpty()) return Res(false, "Не указано приложение")
        val pm = svc.packageManager

        var launch: Intent? = if (query.contains('.')) pm.getLaunchIntentForPackage(query) else null
        var label = query
        if (launch == null) {
            val found = findByLabel(pm, query)
            if (found != null) {
                launch = pm.getLaunchIntentForPackage(found.first)
                label = found.second
            }
        }
        if (launch == null) return Res(false, "Приложение «$query» не найдено")
        launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED)
        return try {
            svc.startActivity(launch)
            Res(true, "открыто: $label")
        } catch (e: ActivityNotFoundException) {
            Res(false, "Не удалось открыть «$label»")
        } catch (e: SecurityException) {
            Res(false, "Система не разрешила открыть «$label»")
        }
    }

    /** package + подпись; точное совпадение важнее «начинается с», оно важнее «содержит». */
    private fun findByLabel(pm: PackageManager, query: String): Pair<String, String>? {
        val main = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        val apps = if (Build.VERSION.SDK_INT >= 33) {
            pm.queryIntentActivities(main, PackageManager.ResolveInfoFlags.of(0))
        } else {
            @Suppress("DEPRECATION")
            pm.queryIntentActivities(main, 0)
        }
        val named = apps.map { it.activityInfo.packageName to it.loadLabel(pm).toString() }
        val q = query.lowercase()
        return named.firstOrNull { it.second.lowercase() == q }
            ?: named.firstOrNull { it.second.lowercase().startsWith(q) }
            ?: named.filter { it.second.lowercase().contains(q) }.minByOrNull { it.second.length }
    }

    private fun openSettings(a: AgentAction): Res {
        val action = when (a.setting) {
            "wifi" -> Settings.ACTION_WIFI_SETTINGS
            "bluetooth" -> Settings.ACTION_BLUETOOTH_SETTINGS
            "display" -> Settings.ACTION_DISPLAY_SETTINGS
            "sound" -> Settings.ACTION_SOUND_SETTINGS
            "battery" -> Intent.ACTION_POWER_USAGE_SUMMARY
            "apps" -> Settings.ACTION_APPLICATION_SETTINGS
            "location" -> Settings.ACTION_LOCATION_SOURCE_SETTINGS
            "network" -> Settings.ACTION_WIRELESS_SETTINGS
            "date" -> Settings.ACTION_DATE_SETTINGS
            "language" -> Settings.ACTION_LOCALE_SETTINGS
            "storage" -> Settings.ACTION_INTERNAL_STORAGE_SETTINGS
            "accessibility" -> Settings.ACTION_ACCESSIBILITY_SETTINGS
            else -> Settings.ACTION_SETTINGS
        }
        return try {
            svc.startActivity(Intent(action).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            Res(true, "настройки: ${a.setting ?: "main"}")
        } catch (e: ActivityNotFoundException) {
            // На части прошивок нет отдельного экрана — открываем общие настройки.
            try {
                svc.startActivity(Intent(Settings.ACTION_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                Res(true, "открыты общие настройки")
            } catch (e2: ActivityNotFoundException) {
                Res(false, "Экран настроек не найден")
            }
        }
    }

    private fun clampX(v: Int, width: Int): Float = v.toFloat().coerceIn(1f, (width - 1).toFloat())
    private fun clampY(v: Int, height: Int): Float = v.toFloat().coerceIn(1f, (height - 1).toFloat())
}
