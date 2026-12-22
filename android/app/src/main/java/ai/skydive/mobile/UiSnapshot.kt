package ai.skydive.mobile

import android.graphics.Rect
import android.util.Base64
import android.view.accessibility.AccessibilityNodeInfo
import org.json.JSONArray
import org.json.JSONObject

/**
 * Снимок интерфейса активного окна в том виде, который принимает backend (`Observation`).
 *
 * Лимиты backend соблюдаются здесь же: не более 300 узлов, строки обрезаны, границы приведены
 * к экрану (иначе центр частично видимого элемента мог бы оказаться за его пределами).
 * Содержимое полей пароля не читается вовсе.
 */
class UiSnapshot private constructor(
    val packageName: String?,
    val nodes: List<Node>,
    private val live: Map<Int, AccessibilityNodeInfo>,
) {
    class Node(
        val id: Int,
        val cls: String?,
        val text: String?,
        val desc: String?,
        val resId: String?,
        val bounds: Rect,
        val clickable: Boolean,
        val editable: Boolean,
        val scrollable: Boolean,
        val checked: Boolean?,
        val password: Boolean,
        val focused: Boolean,
    )

    val hasPassword: Boolean get() = nodes.any { it.password }

    /** id узла — это его индекс в списке. */
    fun node(id: Int): Node? = nodes.getOrNull(id)

    /** «Живой» узел из момента снимка. После смены экрана может устареть — перед использованием вызывай refresh(). */
    fun liveNode(id: Int): AccessibilityNodeInfo? = live[id]

    fun toJson(screenWidth: Int, screenHeight: Int, screenshotJpeg: ByteArray?, secureScreen: Boolean): JSONObject {
        val array = JSONArray()
        for (n in nodes) {
            val item = JSONObject()
            item.put("id", n.id)
            item.putOpt("cls", n.cls)
            item.putOpt("text", n.text)
            item.putOpt("desc", n.desc)
            item.putOpt("res_id", n.resId)
            item.put("bounds", JSONArray(listOf(n.bounds.left, n.bounds.top, n.bounds.right, n.bounds.bottom)))
            item.put("clickable", n.clickable)
            item.put("editable", n.editable)
            item.put("scrollable", n.scrollable)
            if (n.checked != null) item.put("checked", n.checked)
            item.put("password", n.password)
            item.put("focused", n.focused)
            array.put(item)
        }
        val json = JSONObject()
        json.putOpt("package", packageName?.take(MAX_PACKAGE))
        json.put("screen", JSONObject().put("width", screenWidth).put("height", screenHeight))
        json.put("nodes", array)
        json.put("secure_screen", secureScreen)
        if (screenshotJpeg != null) {
            json.put("screenshot_b64", Base64.encodeToString(screenshotJpeg, Base64.NO_WRAP))
            json.put("screenshot_mime", "image/jpeg")
        }
        return json
    }

    companion object {
        private const val MAX_NODES = 300     // Observation.nodes: max_length=300
        private const val MAX_VISITED = 2500  // защита от гигантских деревьев (WebView, длинные списки)
        private const val MAX_DEPTH = 40
        private const val MAX_TEXT = 300
        private const val MAX_CLASS = 120
        private const val MAX_RES_ID = 160
        private const val MAX_PACKAGE = 200

        fun capture(root: AccessibilityNodeInfo, screenWidth: Int, screenHeight: Int): UiSnapshot {
            val nodes = ArrayList<Node>()
            val live = HashMap<Int, AccessibilityNodeInfo>()
            var visited = 0
            val screen = Rect(0, 0, screenWidth, screenHeight)

            fun walk(n: AccessibilityNodeInfo, depth: Int) {
                if (nodes.size >= MAX_NODES || visited >= MAX_VISITED || depth > MAX_DEPTH) return
                visited++
                if (!n.isVisibleToUser) return // невидимое поддерево агенту не нужно

                val password = n.isPassword
                val text = if (password) null else n.text?.toString()?.trim()?.take(MAX_TEXT)?.ifEmpty { null }
                val desc = if (password) null else n.contentDescription?.toString()?.trim()?.take(MAX_TEXT)?.ifEmpty { null }
                val relevant = n.isClickable || n.isEditable || n.isScrollable || n.isCheckable ||
                    password || text != null || desc != null

                if (relevant) {
                    val rect = Rect()
                    n.getBoundsInScreen(rect)
                    if (rect.intersect(screen) && rect.width() > 0 && rect.height() > 0) {
                        val id = nodes.size
                        nodes.add(
                            Node(
                                id = id,
                                cls = n.className?.toString()?.take(MAX_CLASS),
                                text = text,
                                desc = desc,
                                resId = n.viewIdResourceName?.take(MAX_RES_ID),
                                bounds = rect,
                                clickable = n.isClickable && n.isEnabled,
                                editable = n.isEditable,
                                scrollable = n.isScrollable,
                                checked = if (n.isCheckable) n.isChecked else null,
                                password = password,
                                focused = n.isFocused,
                            ),
                        )
                        live[id] = n
                    }
                }
                for (i in 0 until n.childCount) {
                    val child = n.getChild(i) ?: continue
                    walk(child, depth + 1)
                }
            }

            walk(root, 0)
            return UiSnapshot(root.packageName?.toString(), nodes, live)
        }
    }
}
