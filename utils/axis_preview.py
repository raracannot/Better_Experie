# SPDX-License-Identifier: GPL-3.0-or-later
"""坐标轴预览：在世界空间短暂画出矩阵的 X/Y/Z 轴，并按时间淡出。

原 ``pie/preview.py``（更早是 origin_cursor 的 ``core/preview.py``），提到 utils 后
成为所有模块共用的绘制工具。接口参照 ``modal_border.py``：调用方只管 ``show()``，
handler / timer / 淡出 / 重绘全部由本模块管理。

    from ..utils.axis_preview import show
    show([obj.matrix_world])                    # 默认 0.8 秒淡出
    show(matrices, scale=2.0, duration=1.5,
         both_directions=True, highlight_axis=0)

优化点（相对原版）：
* **按需注册**：只有 ``show()`` 后到淡出结束之间才挂着 draw handler，空闲时零开销；
* batch 按 (matrix, scale, both_directions) 缓存，每帧只改 alpha uniform；
* 只重绘当前窗口的 3D 视图；
* 支持双向轴（镜像用）与单轴高亮（其余轴压暗）。
"""

import time

import bpy

# X / Y / Z 标准色
AXIS_COLORS = (
    (1.0, 0.25, 0.25),
    (0.25, 1.0, 0.25),
    (0.2, 0.6, 1.0),
)

DEFAULT_SCALE = 0.6
DEFAULT_DURATION = 0.8
DEFAULT_WIDTH = 3.0
TICK = 0.03

# 非高亮轴的透明度系数
DIM_FACTOR = 0.15

_previews = []
_draw_handle = None
_shader = None
_timer_running = False


def _get_shader():
    global _shader
    if _shader is None:
        import gpu
        _shader = gpu.shader.from_builtin("UNIFORM_COLOR")
    return _shader


def _tag_redraw():
    """只刷当前窗口里的 3D 视图。"""
    window = bpy.context.window
    windows = [window] if window is not None else list(bpy.context.window_manager.windows or [])
    for item in windows:
        screen = item.screen
        if screen is None:
            continue
        for area in screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()


def _build_batches(preview):
    """每个轴一条线段，构建一次反复用。返回 [(batch, color, axis_index), ...]。"""
    from gpu_extras.batch import batch_for_shader
    from mathutils import Vector

    shader = _get_shader()
    matrix = preview["matrix"]
    scale = preview["scale"]
    origin = matrix @ Vector()

    batches = []
    for axis, color in enumerate(preview["colors"]):
        axis_vec = Vector([scale if i == axis else 0.0 for i in range(3)])
        tips = [matrix @ axis_vec]
        if preview["both_directions"]:
            tips.append(matrix @ (-axis_vec))
        for tip in tips:
            batch = batch_for_shader(shader, "LINES", {"pos": (origin, tip)})
            batches.append((batch, color, axis))
    return batches


def _draw():
    if not _previews:
        return

    import gpu

    shader = _get_shader()
    now = time.time()

    gpu.state.blend_set("ALPHA")
    gpu.state.depth_test_set("NONE")

    for preview in _previews:
        if preview.get("batches") is None:
            try:
                preview["batches"] = _build_batches(preview)
            except Exception:
                preview["batches"] = ()
                continue

        elapsed = now - preview["start"]
        alpha = max(0.0, 1.0 - elapsed / preview["duration"])
        gpu.state.line_width_set(preview["width"])

        shader.bind()
        highlight = preview["highlight_axis"]
        for batch, color, axis in preview["batches"]:
            a = alpha
            if highlight is not None and axis != highlight:
                a *= DIM_FACTOR
            shader.uniform_float("color", (color[0], color[1], color[2], a))
            batch.draw(shader)


def _tick():
    global _timer_running

    now = time.time()
    _previews[:] = [p for p in _previews if (now - p["start"]) < p["duration"]]

    if not _previews:
        # 没有内容了就摘掉 handler：空闲时零开销（timer 靠返回 None 自停）
        _stop_handler()
        _timer_running = False
        return None

    _tag_redraw()
    return TICK


def _stop_handler():
    """只摘 draw handler，不动 timer（供 timer 内部调用）。"""
    global _draw_handle
    if _draw_handle is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(_draw_handle, "WINDOW")
        except Exception:
            pass
        _draw_handle = None


def _stop():
    """外部调用：摘 handler + 停 timer。"""
    global _timer_running

    _stop_handler()
    if _timer_running and bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
    _timer_running = False


def _ensure_running():
    global _draw_handle, _timer_running

    if _draw_handle is None:
        _draw_handle = bpy.types.SpaceView3D.draw_handler_add(_draw, (), "WINDOW", "POST_VIEW")

    if not _timer_running:
        _timer_running = True
        if not bpy.app.timers.is_registered(_tick):
            bpy.app.timers.register(_tick, first_interval=TICK)


def show(matrices, scale=DEFAULT_SCALE, duration=DEFAULT_DURATION, width=DEFAULT_WIDTH,
         colors=AXIS_COLORS, both_directions=False, highlight_axis=None):
    """显示一组世界矩阵的坐标轴预览，按 duration 秒线性淡出。

    matrices       一个 4x4 矩阵，或矩阵列表
    scale          轴长度（世界单位）
    duration       淡出时长（秒）
    width          线宽
    colors         三轴颜色，默认 AXIS_COLORS
    both_directions  True 时每个轴正负方向都画（镜像反馈用）
    highlight_axis  0/1/2 时只亮这个轴，其余压暗；None 表示不压暗
    """
    if bpy.app.background:
        return
    if matrices is None:
        return

    if not isinstance(matrices, (list, tuple)):
        matrices = [matrices]

    start = time.time()
    duration = max(0.05, duration)
    scale = max(0.01, scale)
    width = max(0.5, width)

    for matrix in matrices:
        if matrix is None:
            continue
        _previews.append({
            "matrix": matrix.copy(),
            "start": start,
            "duration": duration,
            "scale": scale,
            "width": width,
            "colors": tuple(colors),
            "both_directions": bool(both_directions),
            "highlight_axis": highlight_axis,
            "batches": None,
        })

    _ensure_running()
    _tag_redraw()


def show_matrix(matrices):
    """兼容旧接口：``pie.preview.show_matrix`` 的默认参数版本。"""
    show(matrices)


def clear():
    """立即清空所有预览（并摘掉 handler）。"""
    _previews.clear()
    _stop()
    _tag_redraw()


def register():
    pass


def unregister():
    global _shader

    _previews.clear()
    _stop()
    _shader = None
