# 活动样条工具：设置首点 / 切换方向，并在操作后高亮首尾端点

import math
import time

import bpy
import gpu
from gpu_extras.batch import batch_for_shader
from mathutils import Vector
import numpy as np


HEAD_COLOR = (1.0, 0.0, 0.0)
TAIL_COLOR = (0.15, 0.4, 1.0)
FADE_DURATION = 1.0
TICK = 0.03

_ANGLES = np.array([i * math.pi / 4.0 for i in range(8)], dtype=np.float32)
_COS_A = np.cos(_ANGLES)
_SIN_A = np.sin(_ANGLES)

_preview_state = {
    "handler": None,
    "coords": None,
    "alpha": 1.0,
    "start_time": 0.0,
}

_gpu_buf = {
    "idx_seq": None,
    "n_coords": 0,
}

_shader = None


def _tag_redraw_all_3dviews():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


def _get_shader():
    global _shader
    if _shader is None:
        _shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    return _shader


def _get_or_build_idx_seq(n_coords):
    if _gpu_buf["n_coords"] == n_coords and _gpu_buf["idx_seq"] is not None:
        return _gpu_buf["idx_seq"]

    count = n_coords * 8 * 3
    idx = np.empty(count, dtype=np.int32)
    off = 0
    for i in range(n_coords):
        center = i * 9
        for j in range(8):
            p1 = center + 1 + j
            p2 = center + 1 + (j + 1) % 8
            idx[off] = center
            idx[off + 1] = p1
            idx[off + 2] = p2
            off += 3

    _gpu_buf["idx_seq"] = idx
    _gpu_buf["n_coords"] = n_coords
    return idx


def _draw_callback_px():
    coords_groups = _preview_state.get("coords")
    if coords_groups is None or _preview_state["alpha"] <= 0:
        return

    rv3d = getattr(bpy.context, "region_data", None)
    if rv3d is None:
        return

    view_inv = rv3d.view_matrix.inverted()
    cam_right = np.array(view_inv.col[0].to_3d().normalized(), dtype=np.float32)
    cam_up = np.array(view_inv.col[1].to_3d().normalized(), dtype=np.float32)
    cam_pos = np.array(view_inv.translation, dtype=np.float32)

    shader = _get_shader()
    is_xray = False
    space_data = getattr(bpy.context, "space_data", None)
    if space_data is not None and space_data.type == 'VIEW_3D':
        is_xray = space_data.shading.show_xray

    gpu.state.blend_set('ALPHA')
    gpu.state.depth_test_set('NONE' if is_xray else 'LESS_EQUAL')
    try:
        shader.bind()
        for coords_np, color in zip(coords_groups, (HEAD_COLOR, TAIL_COLOR)):
            n = len(coords_np)
            if n == 0:
                continue

            if rv3d.is_perspective:
                radii = np.linalg.norm(coords_np - cam_pos, axis=1, keepdims=True) * 0.002
            else:
                radii = np.full((n, 1), rv3d.view_distance * 0.002, dtype=np.float32)

            total = n * 9
            all_verts = np.empty((total, 3), dtype=np.float32)
            all_verts[0::9] = coords_np

            for i in range(8):
                direction = cam_right * _COS_A[i] + cam_up * _SIN_A[i]
                all_verts[i + 1::9] = coords_np + direction * radii

            idx_seq = _get_or_build_idx_seq(n)
            batch = batch_for_shader(shader, 'TRIS', {"pos": all_verts}, indices=idx_seq)
            shader.uniform_float(
                "color", (color[0], color[1], color[2], _preview_state["alpha"])
            )
            batch.draw(shader)
    finally:
        gpu.state.blend_set('NONE')
        gpu.state.depth_test_set('LESS_EQUAL')


def _timer_fade_out():
    if _preview_state["coords"] is None:
        _remove_draw_handler()
        return None

    elapsed = time.time() - _preview_state["start_time"]
    if elapsed >= FADE_DURATION:
        _preview_state["alpha"] = 0.0
        _preview_state["coords"] = None
        _remove_draw_handler()
        _tag_redraw_all_3dviews()
        return None

    _preview_state["alpha"] = max(0.0, 1.0 - elapsed / FADE_DURATION)
    _tag_redraw_all_3dviews()
    return TICK


def _remove_draw_handler():
    handler = _preview_state.get("handler")
    if handler is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(handler, 'WINDOW')
        except Exception:
            pass
        _preview_state["handler"] = None


def _cleanup_preview():
    _remove_draw_handler()
    if bpy.app.timers.is_registered(_timer_fade_out):
        bpy.app.timers.unregister(_timer_fade_out)
    _preview_state["coords"] = None
    _preview_state["alpha"] = 0.0


def _endpoint_groups(obj, spline_indices=None):
    """返回 (头点数组, 尾点数组)，都是世界坐标。"""
    matrix_world = obj.matrix_world
    head_coords = []
    tail_coords = []

    for index, spline in enumerate(obj.data.splines):
        if spline_indices is not None and index not in spline_indices:
            continue

        if spline.type == 'BEZIER':
            points = spline.bezier_points
            if not points:
                continue
            first = points[0].co.copy()
            last = points[-1].co.copy()
        else:
            points = spline.points
            if not points:
                continue
            first = Vector(points[0].co[:3])
            last = Vector(points[-1].co[:3])

        head_coords.append(matrix_world @ first)
        if len(points) > 1:
            tail_coords.append(matrix_world @ last)

    return (
        np.array(head_coords, dtype=np.float32).reshape(-1, 3),
        np.array(tail_coords, dtype=np.float32).reshape(-1, 3),
    )


def _show_endpoint_highlight(obj, spline_indices=None):
    if bpy.app.background:
        return

    coords_groups = _endpoint_groups(obj, spline_indices)
    if not len(coords_groups[0]) and not len(coords_groups[1]):
        return

    _remove_draw_handler()
    _preview_state["coords"] = coords_groups
    _preview_state["start_time"] = time.time()
    _preview_state["alpha"] = 1.0
    _preview_state["handler"] = bpy.types.SpaceView3D.draw_handler_add(
        _draw_callback_px, (), 'WINDOW', 'POST_VIEW'
    )

    if not bpy.app.timers.is_registered(_timer_fade_out):
        bpy.app.timers.register(_timer_fade_out)

    _tag_redraw_all_3dviews()


def _deselect_all_bezier(splines):
    for spline in splines:
        for bp in spline.bezier_points:
            bp.select_control_point = False
            bp.select_left_handle = False
            bp.select_right_handle = False


def _spline_has_selection(spline):
    if spline.type == 'BEZIER':
        return any(
            bp.select_control_point or bp.select_left_handle or bp.select_right_handle
            for bp in spline.bezier_points
        )
    return any(point.select for point in spline.points)


class BetterExperie_OT_CurveSetFirstPoints(bpy.types.Operator):
    bl_idname = "better_experie.curve_set_first_points"
    bl_label = "设置样条首点"
    bl_description = "把所选控制点设为对应 Bezier 样条的首点"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (
            obj is not None
            and obj.type == 'CURVE'
            and context.mode == 'EDIT_CURVE'
        )

    def execute(self, context):
        curve = context.active_object
        if curve is None or curve.type != 'CURVE':
            return {'CANCELLED'}

        splines = curve.data.splines
        if any(spline.type != 'BEZIER' for spline in splines):
            self.report({'WARNING'}, "所有样条必须为 Bezier 类型")
            return {'CANCELLED'}
        if not len(splines):
            return {'CANCELLED'}

        cyclic_splines = [
            i for i, spline in enumerate(splines) if spline.use_cyclic_u
        ]

        # 非闭合样条：只有选中末点时才需要反向，把它变成首点。
        splines_to_invert = []
        for i, spline in enumerate(splines):
            if i in cyclic_splines:
                continue
            points = spline.bezier_points
            if points and points[-1].select_control_point:
                splines_to_invert.append(i)

        # 闭合样条：循环重排，把选中的控制点放到最后一位。
        cyclic_new_first = {}
        for i in cyclic_splines:
            for t, bp in enumerate(splines[i].bezier_points):
                if (
                    bp.select_control_point
                    or bp.select_right_handle
                    or bp.select_left_handle
                ):
                    cyclic_new_first[i] = t
                    break

        for i, selected_index in cyclic_new_first.items():
            spline = splines[i]
            points = spline.bezier_points
            count = len(points)
            if not count:
                continue

            old_data = []
            for bp in points:
                old_data.append((
                    bp.co.copy(),
                    bp.handle_left_type,
                    bp.handle_right_type,
                    bp.handle_left.copy(),
                    bp.handle_right.copy(),
                ))

            for t, bp in enumerate(points):
                co, left_type, right_type, left, right = old_data[
                    (t + selected_index + 1) % count
                ]
                bp.co = co.copy()
                bp.handle_left_type = 'FREE'
                bp.handle_right_type = 'FREE'
                bp.handle_left = left.copy()
                bp.handle_right = right.copy()
                bp.handle_left_type = left_type
                bp.handle_right_type = right_type

        # 非闭合样条的反向交给 Blender 内置的方向切换，每次只选中目标样条。
        for i in splines_to_invert:
            _deselect_all_bezier(splines)
            splines[i].bezier_points[0].select_control_point = True
            result = bpy.ops.curve.switch_direction()
            if 'FINISHED' not in result:
                return result

        # 保持原来的选中反馈：闭合选最后一点，非闭合选第一个点。
        _deselect_all_bezier(splines)
        for i, spline in enumerate(splines):
            points = spline.bezier_points
            if not points:
                continue
            bp = points[-1] if spline.use_cyclic_u else points[0]
            bp.select_control_point = True
            bp.select_right_handle = True
            bp.select_left_handle = True

        context.view_layer.update()
        _show_endpoint_highlight(curve)
        self.report({'INFO'}, "首点已设置（红色线头，蓝色线尾）")
        return {'FINISHED'}


class BetterExperie_OT_CurveSwitchDirection(bpy.types.Operator):
    bl_idname = "better_experie.curve_switch_direction"
    bl_label = "切换样条方向"
    bl_description = "切换所选样条的方向，并高亮首尾点（头红、尾蓝）"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (
            obj is not None
            and obj.type == 'CURVE'
            and context.mode == 'EDIT_CURVE'
        )

    def execute(self, context):
        obj = context.active_object
        if obj is None or obj.type != 'CURVE':
            return {'CANCELLED'}

        affected = [
            i for i, spline in enumerate(obj.data.splines)
            if _spline_has_selection(spline)
        ]
        result = bpy.ops.curve.switch_direction()
        if 'FINISHED' not in result:
            return result
        if affected:
            _show_endpoint_highlight(obj, affected)
        self.report({'INFO'}, "切换样条方向（红色线头，蓝色线尾）")
        return {'FINISHED'}


def draw_active_spline_tools(self, context):
    obj = context.active_object
    if obj is None or obj.type != 'CURVE':
        return

    layout = self.layout
    layout.separator()
    row = layout.row(align=True)
    row.operator(BetterExperie_OT_CurveSetFirstPoints.bl_idname, text="设置首点")
    row.operator(BetterExperie_OT_CurveSwitchDirection.bl_idname, text="切换方向")


classes = (
    BetterExperie_OT_CurveSetFirstPoints,
    BetterExperie_OT_CurveSwitchDirection,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.VIEW3D_PT_active_spline.append(draw_active_spline_tools)


def unregister():
    bpy.types.VIEW3D_PT_active_spline.remove(draw_active_spline_tools)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
    _cleanup_preview()
    global _shader
    _shader = None
