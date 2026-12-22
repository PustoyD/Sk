package ai.skydive.mobile

import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.TimeUnit

data class BackendConfig(val url: String, val token: String)

/** Действие, которое backend предлагает исполнить. Уже проверено сервером. */
data class AgentAction(
    val id: String,
    val kind: String,
    val nodeId: Int?,
    val x: Int?,
    val y: Int?,
    val x2: Int?,
    val y2: Int?,
    val text: String?,
    val direction: String?,
    val app: String?,
    val setting: String?,
    val durationMs: Int?,
    val targetLabel: String?,
    val reason: String,
    val risk: String,
    val requiresConfirmation: Boolean,
)

data class ActionOutcome(val actionId: String, val status: String, val detail: String?)

data class StepResult(
    val step: Int,
    val status: String, // proposal | ask_user | blocked | done | failed
    val provider: String,
    val message: String,
    val action: AgentAction?,
    val warnings: List<String>,
)

class BackendException(message: String) : Exception(message)

/**
 * Синхронный клиент. Вызывать только из фонового потока (Dispatchers.IO).
 * Токен и адрес задаёт пользователь; ключи ИИ-провайдеров в приложении не хранятся никогда.
 */
class BackendClient(baseUrl: String, private val token: String) {
    private val base = baseUrl.trim().trimEnd('/')
    private val jsonType = "application/json; charset=utf-8".toMediaType()
    private val http = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(180, TimeUnit.SECONDS) // до 3 провайдеров подряд по 45 с при fallback
        .build()

    fun createSession(task: String, provider: String, width: Int, height: Int, locale: String): String {
        val body = JSONObject()
            .put("task", task)
            .put("device", "android")
            .put("provider", provider)
            .put("locale", locale)
            .put("screen", JSONObject().put("width", width).put("height", height))
        return call("POST", "/v1/sessions", body).getString("session_id")
    }

    fun step(sessionId: String, last: ActionOutcome?, userReply: String?, observation: JSONObject?): StepResult {
        val body = JSONObject()
        if (last != null) {
            val r = JSONObject().put("action_id", last.actionId).put("status", last.status)
            if (last.detail != null) r.put("detail", last.detail.take(300))
            body.put("last_result", r)
        }
        if (!userReply.isNullOrBlank()) body.put("user_reply", userReply)
        if (observation != null) body.put("observation", observation)
        return parseStep(call("POST", "/v1/sessions/$sessionId/step", body))
    }

    fun cancel(sessionId: String) {
        call("DELETE", "/v1/sessions/$sessionId", null)
    }

    private fun call(method: String, path: String, body: JSONObject?): JSONObject {
        val builder = try {
            Request.Builder().url("$base$path")
        } catch (e: IllegalArgumentException) {
            throw BackendException("Некорректный адрес backend: $base")
        }
        builder.header("Authorization", "Bearer $token")
        when (method) {
            "POST" -> builder.post((body ?: JSONObject()).toString().toRequestBody(jsonType))
            "DELETE" -> builder.delete()
            else -> builder.get()
        }
        val result: JSONObject = try {
            http.newCall(builder.build()).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                if (!resp.isSuccessful) {
                    val detail = runCatching { JSONObject(text).opt("detail")?.toString() }.getOrNull() ?: text.take(200)
                    throw BackendException(
                        when (resp.code) {
                            401 -> "Backend отклонил токен (401). Проверь токен в приложении и SKYDIVE_API_TOKEN на сервере."
                            503 -> "Backend недоступен или не настроен (503): $detail"
                            else -> "Ошибка backend ${resp.code}: $detail"
                        }
                    )
                }
                JSONObject(if (text.isBlank()) "{}" else text)
            }
        } catch (e: IOException) {
            throw BackendException("Нет связи с backend ($base): ${e.message}")
        }
        return result
    }

    private fun parseStep(j: JSONObject): StepResult {
        val a = j.optJSONObject("action")
        val warnings = j.optJSONArray("warnings")
        return StepResult(
            step = j.optInt("step"),
            status = j.getString("status"),
            provider = j.optString("provider"),
            message = j.optString("message"),
            action = a?.let {
                AgentAction(
                    id = it.getString("id"),
                    kind = it.getString("kind"),
                    nodeId = it.optIntOrNull("node_id"),
                    x = it.optIntOrNull("x"),
                    y = it.optIntOrNull("y"),
                    x2 = it.optIntOrNull("x2"),
                    y2 = it.optIntOrNull("y2"),
                    text = it.optStringOrNull("text"),
                    direction = it.optStringOrNull("direction"),
                    app = it.optStringOrNull("app"),
                    setting = it.optStringOrNull("setting"),
                    durationMs = it.optIntOrNull("duration_ms"),
                    targetLabel = it.optStringOrNull("target_label"),
                    reason = it.optString("reason"),
                    risk = it.optString("risk", "low"),
                    requiresConfirmation = it.optBoolean("requires_confirmation", true),
                )
            },
            warnings = (0 until (warnings?.length() ?: 0)).map { warnings!!.getString(it) },
        )
    }

    private fun JSONObject.optIntOrNull(key: String): Int? = if (has(key) && !isNull(key)) getInt(key) else null
    private fun JSONObject.optStringOrNull(key: String): String? = if (has(key) && !isNull(key)) getString(key) else null
}
