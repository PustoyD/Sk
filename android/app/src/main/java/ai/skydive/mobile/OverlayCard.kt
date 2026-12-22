package ai.skydive.mobile

import android.accessibilityservice.AccessibilityService
import android.content.Context
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.drawable.GradientDrawable
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlin.coroutines.resume

/**
 * Карточка поверх чужого приложения для подтверждений и ручных шагов.
 *
 * Использует окно типа TYPE_ACCESSIBILITY_OVERLAY: отдельное разрешение «поверх других окон»
 * не нужно, а пользователь остаётся в том приложении, где агент работает. Окно не забирает
 * фокус ввода, поэтому текст здесь не вводится — вопросы с вводом задаются в MainActivity.
 */
class OverlayCard(private val svc: AccessibilityService) {

    enum class Tone(val color: Int) {
        NORMAL(Color.parseColor("#8AB4F8")),
        WARNING(Color.parseColor("#FFB74D")),
        DANGER(Color.parseColor("#FF6B6B")),
    }

    /** Показывает карточку и возвращает значение нажатой кнопки. При отмене корутины карточка убирается. */
    suspend fun <T> ask(title: String, body: String, tone: Tone, choices: List<Pair<String, T>>): T {
        require(choices.isNotEmpty()) { "нужна хотя бы одна кнопка" }
        return withContext(Dispatchers.Main) {
            suspendCancellableCoroutine<T> { cont ->
                val wm = svc.getSystemService(Context.WINDOW_SERVICE) as WindowManager
                var shown = false
                lateinit var view: View

                fun remove() {
                    if (shown) {
                        shown = false
                        runCatching { wm.removeView(view) }
                    }
                }

                view = build(title, body, tone, choices) { value ->
                    remove()
                    if (cont.isActive) cont.resume(value)
                }
                val params = WindowManager.LayoutParams(
                    WindowManager.LayoutParams.MATCH_PARENT,
                    WindowManager.LayoutParams.WRAP_CONTENT,
                    WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,
                    WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL,
                    PixelFormat.TRANSLUCENT,
                ).apply { gravity = Gravity.BOTTOM }

                wm.addView(view, params)
                shown = true
                // Отмена может прийти из любого потока, а убирать окно нужно в главном.
                cont.invokeOnCancellation { Handler(Looper.getMainLooper()).post { remove() } }
            }
        }
    }

    private fun <T> build(
        title: String, body: String, tone: Tone, choices: List<Pair<String, T>>, onChoice: (T) -> Unit,
    ): View {
        val ctx: Context = svc
        fun dp(v: Int) = (v * ctx.resources.displayMetrics.density).toInt()

        val card = LinearLayout(ctx).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(16), dp(14), dp(16), dp(14))
            background = GradientDrawable().apply {
                setColor(Color.parseColor("#1B1B26"))
                setStroke(dp(2), tone.color)
                cornerRadius = dp(16).toFloat()
            }
        }
        card.addView(TextView(ctx).apply {
            text = title
            setTextColor(tone.color)
            textSize = 16f
            setTypeface(typeface, android.graphics.Typeface.BOLD)
        })
        val bodyView = TextView(ctx).apply {
            text = body
            setTextColor(Color.parseColor("#E6E3F0"))
            textSize = 14f
            setPadding(0, dp(8), 0, dp(12))
        }
        // Длинный текст прокручивается, но карточка не вырастает на весь экран.
        val maxBodyHeight = (ctx.resources.displayMetrics.heightPixels * 0.35f).toInt()
        card.addView(CappedScrollView(ctx, maxBodyHeight).apply {
            addView(bodyView)
        }, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT))

        val buttons = LinearLayout(ctx).apply { orientation = LinearLayout.HORIZONTAL }
        choices.forEachIndexed { index, (label, value) ->
            buttons.addView(Button(ctx).apply {
                text = label
                isAllCaps = false
                setOnClickListener { onChoice(value) }
            }, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                if (index > 0) marginStart = dp(8)
            })
        }
        card.addView(buttons)

        return FrameLayout(ctx).apply {
            setPadding(dp(12), dp(12), dp(12), dp(24))
            addView(card)
        }
    }
}

/** ScrollView, который не выше maxHeight пикселей: короткий текст занимает своё место, длинный прокручивается. */
private class CappedScrollView(context: Context, private val maxHeight: Int) : ScrollView(context) {
    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        super.onMeasure(widthMeasureSpec, MeasureSpec.makeMeasureSpec(maxHeight, MeasureSpec.AT_MOST))
    }
}
