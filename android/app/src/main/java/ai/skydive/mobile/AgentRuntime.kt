package ai.skydive.mobile

import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.DisplayMetrics
import android.view.WindowManager
import android.widget.Toast
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.util.Locale

data class AgentConfig(
    val backendUrl: String,
    val token: String,
    /** auto | gemini | claude | openai */
    val provider: String,
    val sendScreenshots: Boolean,
)

data class AgentUiState(
    val running: Boolean = false,
    val status: String = "Готов к запуску",
    val log: List<String> = emptyList(),
    /** Вопрос агента, на который нужен текстовый ответ в приложении. */
    val question: String? = null,
)

/**
 * Цикл агента на устройстве:  наблюдение → backend выбирает действие → подтверждение → исполнение → …
 *
 * Живёт в процессе приложения (не в Activity), поэтому поворот экрана или уход в другое приложение
 * ему не мешают; процесс держит включённый сервис доступности. Activity лишь отображает [state].
 *
 * Протокол с backend:
 *  - после `proposal` следующий шаг ОБЯЗАТЕЛЬНО несёт результат этого действия (иначе 409);
 *  - после `ask_user` / `blocked` результата нет — отправляется ответ пользователя или просто новое наблюдение;
 *  - `done` / `failed` закрывают сессию.
 */
object AgentRuntime {
    private const val MAX_LOG_LINES = 200
    private const val HARD_STEP_CAP = 120 // страховка клиента поверх лимита шагов на backend

    private val _state = MutableStateFlow(AgentUiState())
    val state: StateFlow<AgentUiState> = _state.asStateFlow()

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val replies = Channel<String>(Channel.CONFLATED)

    @Volatile
    private var job: Job? = null

    private class Finish(val success: Boolean, val message: String)

    /** Ответ пользователя на карточку подтверждения. */
    private enum class Verdict { RUN, DENY, STOP }

    fun isRunning(): Boolean = job?.isActive == true

    /** false — уже идёт задача или сервис доступности не включён. */
    fun start(config: AgentConfig, task: String): Boolean {
        if (isRunning()) return false
        val svc = SkydiveAccessibilityService.instance ?: return false
        replies.tryReceive() // сбросить забытый ответ от прошлой сессии
        _state.value = AgentUiState(running = true, status = "Запускаю…")
        job = scope.launch { run(svc, config, task) }
        return true
    }

    fun cancel() {
        if (isRunning()) status("Останавливаю…")
        job?.cancel()
    }

    fun submitReply(text: String) {
        val clean = text.trim()
        if (clean.isNotEmpty()) replies.trySend(clean)
    }

    internal fun onServiceLost() {
        job?.cancel()
    }

    // ------------------------------------------------------------------ основной цикл
    private suspend fun run(svc: SkydiveAccessibilityService, cfg: AgentConfig, task: String) {
        val client = BackendClient(cfg.backendUrl, cfg.token)
        var sessionId: String? = null
        try {
            val (w, h) = screenSize(svc)
            status("Создаю сессию…")
            val id = io { client.createSession(task, cfg.provider, w, h, Locale.getDefault().language) }
            sessionId = id
            log("Задача: $task")
            val end = loop(svc, client, id, cfg)
            finish(svc, end.success, end.message)
        } catch (e: CancellationException) {
            status("Остановлено")
            log("■ Остановлено")
            throw e
        } catch (e: BackendException) {
            finish(svc, false, e.message ?: "Ошибка backend")
        } catch (e: Exception) {
            finish(svc, false, "Внутренняя ошибка: ${e.javaClass.simpleName}")
        } finally {
            sessionId?.let { id ->
                withContext(NonCancellable) { runCatching { io { client.cancel(id) } } }
            }
            _state.update { it.copy(running = false, question = null) }
        }
    }

    private suspend fun loop(svc: SkydiveAccessibilityService, client: BackendClient, sessionId: String, cfg: AgentConfig): Finish {
        val executor = ActionExecutor(svc)
        val overlay = OverlayCard(svc)
        var last: ActionOutcome? = null
        var reply: String? = null

        for (n in 1..HARD_STEP_CAP) {
            val (width, height) = screenSize(svc)
            val (snapshot, observation) = observe(svc, cfg, width, height)

            status("Думаю… (шаг $n)")
            val res = io { client.step(sessionId, last, reply, observation) }
            last = null
            reply = null
            res.warnings.forEach { log("⚠ $it") }

            when (res.status) {
                "proposal" -> {
                    val action = res.action ?: throw BackendException("Backend не прислал действие")
                    log("▶ ${describe(action)}  [${res.provider}]")
                    val verdict = if (action.requiresConfirmation) confirm(overlay, res, action) else Verdict.RUN
                    if (verdict == Verdict.STOP) return Finish(false, "Остановлено пользователем")
                    last = if (verdict == Verdict.DENY) {
                        log("✖ Отклонено пользователем")
                        ActionOutcome(action.id, "denied", "Пользователь отклонил действие")
                    } else {
                        status("Выполняю…")
                        executor.execute(action, snapshot, width, height).also {
                            log(if (it.status == "ok") "✔ Выполнено" else "✖ Не вышло: ${it.detail ?: "без подробностей"}")
                        }
                    }
                }
                "ask_user" -> reply = askInApp(svc, res.message)
                "blocked" -> if (!manualStep(overlay, res.message)) return Finish(false, "Остановлено пользователем")
                "done" -> return Finish(true, res.message)
                "failed" -> return Finish(false, res.message)
                else -> throw BackendException("Неизвестный статус ответа: ${res.status}")
            }
        }
        return Finish(false, "Достигнут лимит шагов на устройстве ($HARD_STEP_CAP)")
    }

    // ------------------------------------------------------------------ шаги цикла
    private suspend fun observe(
        svc: SkydiveAccessibilityService, cfg: AgentConfig, width: Int, height: Int,
    ): Pair<UiSnapshot?, JSONObject?> {
        val snapshot = svc.snapshot(width, height) ?: return Pair(null, null)
        var jpeg: ByteArray? = null
        var secure = false
        // Скриншот — только если пользователь разрешил и на экране нет полей пароля.
        if (cfg.sendScreenshots && !snapshot.hasPassword) {
            when (val shot = svc.screenshotJpeg()) {
                is SkydiveAccessibilityService.Shot.Ok -> jpeg = shot.jpeg
                SkydiveAccessibilityService.Shot.Secure -> secure = true
                SkydiveAccessibilityService.Shot.Unavailable -> Unit
            }
        }
        return Pair(snapshot, snapshot.toJson(width, height, jpeg, secure))
    }

    private suspend fun confirm(overlay: OverlayCard, res: StepResult, action: AgentAction): Verdict {
        val high = action.risk == "high"
        val tone = when (action.risk) {
            "high" -> OverlayCard.Tone.DANGER
            "medium" -> OverlayCard.Tone.WARNING
            else -> OverlayCard.Tone.NORMAL
        }
        val body = buildString {
            append(describe(action))
            if (action.reason.isNotBlank()) append("\n\nЗачем: ").append(action.reason)
            res.warnings.forEach { append("\n\n⚠ ").append(it) }
        }
        status("Жду подтверждения…")
        return overlay.ask(
            title = if (high) "⚠ Опасное действие. Выполнить?" else "Выполнить действие?",
            body = body,
            tone = tone,
            choices = listOf("Стоп" to Verdict.STOP, "Отклонить" to Verdict.DENY, "Выполнить" to Verdict.RUN),
        )
    }

    /** Экран защищён: пользователь делает шаг сам и нажимает «Продолжить» прямо поверх приложения. */
    private suspend fun manualStep(overlay: OverlayCard, message: String): Boolean {
        status("Нужен твой шаг")
        log("✋ $message")
        return overlay.ask(
            title = "Нужно твоё действие",
            body = message,
            tone = OverlayCard.Tone.WARNING,
            choices = listOf("Остановить" to false, "Продолжить" to true),
        )
    }

    /** Вопросу нужен текстовый ответ, а окно поверх чужого приложения ввод не принимает — зовём MainActivity. */
    private suspend fun askInApp(svc: SkydiveAccessibilityService, question: String): String {
        log("? $question")
        status("Жду ответ в приложении Skydive AI")
        replies.tryReceive()
        _state.update { it.copy(question = question) }
        val opened = runCatching {
            svc.startActivity(
                Intent(svc, MainActivity::class.java).addFlags(
                    Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_REORDER_TO_FRONT or Intent.FLAG_ACTIVITY_SINGLE_TOP,
                ),
            )
        }.isSuccess
        if (!opened) log("Система не дала открыть приложение сама — открой Skydive AI и ответь на вопрос.")
        toast(svc, "Skydive AI ждёт твой ответ")

        val answer = replies.receive()
        _state.update { it.copy(question = null) }
        log("✉ Ответ отправлен")
        // MainActivity сворачивается сама после ответа; ждём, пока вернётся целевое приложение,
        // иначе следующий снимок экрана окажется снимком самого Skydive AI.
        svc.awaitSettled(minMs = 700)
        return answer
    }

    // ------------------------------------------------------------------ вспомогательное
    private fun describe(a: AgentAction): String {
        val target = a.targetLabel?.let { "«$it»" }
        return when (a.kind) {
            "tap" -> "Нажать ${target ?: "(${a.x}, ${a.y})"}"
            "type_text" -> "Ввести текст${target?.let { " в поле $it" } ?: ""}: «${(a.text ?: "").take(200)}»"
            "scroll" -> "Прокрутить: ${directionRu(a.direction)}"
            "swipe" -> "Свайп (${a.x}, ${a.y}) → (${a.x2}, ${a.y2})"
            "open_app" -> "Открыть приложение «${a.app}»"
            "open_settings" -> "Открыть настройки: ${a.setting ?: "главные"}"
            "back" -> "Нажать «Назад»"
            "home" -> "Перейти на главный экран"
            "wait" -> "Подождать ${(a.durationMs ?: 1500)} мс"
            else -> a.kind
        }
    }

    private fun directionRu(direction: String?): String = when (direction) {
        "up" -> "вверх"
        "down" -> "вниз"
        "left" -> "влево"
        "right" -> "вправо"
        else -> direction ?: "?"
    }

    private fun screenSize(context: Context): Pair<Int, Int> {
        val wm = context.getSystemService(Context.WINDOW_SERVICE) as WindowManager
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            val b = wm.maximumWindowMetrics.bounds
            return Pair(b.width(), b.height())
        }
        val m = DisplayMetrics()
        @Suppress("DEPRECATION")
        wm.defaultDisplay.getRealMetrics(m)
        return Pair(m.widthPixels, m.heightPixels)
    }

    private fun finish(svc: Context, success: Boolean, message: String) {
        val text = message.ifBlank { if (success) "Готово" else "Не удалось" }
        status(if (success) "Готово" else "Остановлено")
        log((if (success) "✔ " else "■ ") + text)
        toast(svc, text)
    }

    private fun toast(context: Context, text: String) {
        Handler(Looper.getMainLooper()).post { Toast.makeText(context, text.take(200), Toast.LENGTH_LONG).show() }
    }

    private fun status(text: String) = _state.update { it.copy(status = text) }

    private fun log(line: String) = _state.update { it.copy(log = (it.log + line).takeLast(MAX_LOG_LINES)) }

    private suspend fun <T> io(block: () -> T): T = withContext(Dispatchers.IO) { block() }
}
