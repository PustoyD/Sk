package ai.skydive.mobile

import ai.skydive.mobile.databinding.ActivityMainBinding
import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.provider.Settings
import android.view.View
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.launch

/**
 * Экран управления: настройки подключения, запуск/остановка задачи, журнал и ответы на вопросы агента.
 * Сам цикл агента живёт в [AgentRuntime] и не зависит от жизненного цикла этого экрана.
 */
class MainActivity : AppCompatActivity() {
    private lateinit var binding: ActivityMainBinding
    private val prefs by lazy { getSharedPreferences(PREFS, Context.MODE_PRIVATE) }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)

        restoreSettings()

        binding.accessibilityButton.setOnClickListener {
            startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
        }
        binding.startButton.setOnClickListener { onStartClicked() }
        binding.stopButton.setOnClickListener { AgentRuntime.cancel() }
        binding.replyButton.setOnClickListener {
            val reply = binding.replyInput.text.toString().trim()
            if (reply.isEmpty()) {
                toast("Напиши ответ")
            } else {
                AgentRuntime.submitReply(reply)
                binding.replyInput.text?.clear()
                moveTaskToBack(true) // вернуться в приложение, с которым работает агент
            }
        }

        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                AgentRuntime.state.collect { render(it) }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        binding.serviceStatusText.text =
            if (SkydiveAccessibilityService.instance != null) "Управление Android: включено ✔"
            else "Управление Android: выключено — нажми «Включить управление Android»"
    }

    override fun onPause() {
        saveSettings()
        super.onPause()
    }

    // ------------------------------------------------------------------ запуск
    private fun onStartClicked() {
        val task = binding.taskInput.text.toString().trim()
        val url = binding.backendUrlInput.text.toString().trim()
        val token = binding.tokenInput.text.toString().trim()
        when {
            task.isEmpty() -> toast("Сначала введи задачу")
            url.isEmpty() || token.isEmpty() -> toast("Укажи адрес backend и токен")
            !url.startsWith("http://") && !url.startsWith("https://") ->
                toast("Адрес должен начинаться с http:// или https://")
            SkydiveAccessibilityService.instance == null -> {
                toast("Сначала включи сервис «Skydive AI» в настройках доступности")
                startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
            }
            else -> {
                saveSettings()
                val config = AgentConfig(url, token, selectedProvider(), binding.screenshotsCheck.isChecked)
                if (AgentRuntime.start(config, task)) {
                    // Агент работает с тем, что на экране: сворачиваем себя, чтобы не мешать целевому приложению.
                    moveTaskToBack(true)
                } else {
                    toast("Задача уже выполняется")
                }
            }
        }
    }

    // ------------------------------------------------------------------ отображение
    private fun render(state: AgentUiState) {
        binding.statusText.text = state.status
        binding.startButton.isEnabled = !state.running
        binding.stopButton.isEnabled = state.running
        binding.logText.text =
            if (state.log.isEmpty()) "Пока пусто" else state.log.takeLast(MAX_VISIBLE_LOG).joinToString("\n")

        val question = state.question
        binding.questionBlock.visibility = if (question != null) View.VISIBLE else View.GONE
        if (question != null) binding.questionText.text = question
    }

    // ------------------------------------------------------------------ настройки
    private fun selectedProvider(): String = when (binding.providerGroup.checkedRadioButtonId) {
        R.id.providerGemini -> "gemini"
        R.id.providerClaude -> "claude"
        R.id.providerOpenai -> "openai"
        else -> "auto"
    }

    private fun restoreSettings() {
        binding.backendUrlInput.setText(prefs.getString(KEY_URL, ""))
        binding.tokenInput.setText(prefs.getString(KEY_TOKEN, ""))
        binding.screenshotsCheck.isChecked = prefs.getBoolean(KEY_SCREENSHOTS, true)
        val id = when (prefs.getString(KEY_PROVIDER, "auto")) {
            "gemini" -> R.id.providerGemini
            "claude" -> R.id.providerClaude
            "openai" -> R.id.providerOpenai
            else -> R.id.providerAuto
        }
        binding.providerGroup.check(id)
    }

    /**
     * Адрес и токен — доступ к СВОЕМУ backend. Ключи ИИ-провайдеров в приложении не хранятся никогда:
     * они лежат только в .env на сервере.
     */
    private fun saveSettings() {
        prefs.edit()
            .putString(KEY_URL, binding.backendUrlInput.text.toString().trim())
            .putString(KEY_TOKEN, binding.tokenInput.text.toString().trim())
            .putString(KEY_PROVIDER, selectedProvider())
            .putBoolean(KEY_SCREENSHOTS, binding.screenshotsCheck.isChecked)
            .apply()
    }

    private fun toast(text: String) = Toast.makeText(this, text, Toast.LENGTH_SHORT).show()

    private companion object {
        const val PREFS = "skydive"
        const val KEY_URL = "backend_url"
        const val KEY_TOKEN = "backend_token"
        const val KEY_PROVIDER = "provider"
        const val KEY_SCREENSHOTS = "send_screenshots"
        const val MAX_VISIBLE_LOG = 80
    }
}
