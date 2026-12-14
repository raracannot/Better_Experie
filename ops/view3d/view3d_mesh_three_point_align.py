# SPDX-License-Identifier: GPL-3.0-or-later
"""三点对齐：通过三组对应点（6 个点）计算空间变换矩阵，实现两套坐标系的精确对齐。

来源：Big_tools 的 ``ops/mesh_obj_align.py``，并入 Better_Experie 时：
* 操作符改名为 ``better_experie.three_point_align``；
* 变换复用 ``utils/origin_cursor_core.transform_selection``（网格 / 曲线 / 曲面 / 骨架），
  另补 META（融球）分支；
* 复制按编辑模式分派到各自的 duplicate 操作符；
* 预览线框按模式取包围盒；
* 支持范围从「网格」扩展到「物体 / 网格 / 曲线 / 曲面 / 骨架 / 融球」。

晶格（EDIT_LATTICE）不在支持范围：``LatticePoint.co`` 在 Blender 5.x 是只读的，
Python 改不了点位置，只能整物体移动，三点对齐对它没有意义。

交互：
    左键放置 / 拖动控制点，每两个点为一组，共三组
    左键双击    翻转同组两个点的顺序
    B          切换自动吸附（吸附到顶点/中点）
    S          切换缩放模式（位移+旋转+缩放 / 仅位移+旋转）
    C          切换移动 / 复制
    X          清空所有定位点
    回车 / 右键  确认执行
    ESC        取消
"""

import math

import bmesh
import bpy
from bpy_extras import view3d_utils
from mathutils import Matrix, Vector

from ...utils.edit_geometry import (
    SUPPORTED_MODES,
    apply_transform,
    bbox_of,
    duplicate_selection,
    is_supported,
    selection_point_sets,
)
from ...utils.gpu_draw import (
    draw_circle_2d,
    draw_dashed_line_2d,
    draw_hud_text,
    draw_lines_3d,
    make_bbox_wireframe,
)
from ...utils.math_3point import compute_3point_transform, is_double_click, ray_cast
from ...utils.modal_border import add_modal_border, remove_modal_border
from ...utils.rara_snapper import RaraSnapper


# ---------------------------------------------------------------------------
# 预览线框
# ---------------------------------------------------------------------------

def preview_lines(context, mat):
    """按 mat 变换后的预览包围盒线框（世界空间线段列表）。"""
    lines = []
    for points in selection_point_sets(context):
        if not points:
            continue
        moved = [mat @ p for p in points]
        box = bbox_of(moved)
        if box:
            lines.extend(make_bbox_wireframe(box[0], box[1]))
    return lines


# ---------------------------------------------------------------------------
# 屏幕上的 6 个控制点
# ---------------------------------------------------------------------------

class ThreePointAlignDrawer:
    def __init__(self, group_size=2, color_map=None):
        self.points = []
        self.active_idx = None
        self.group_size = group_size
        self.color_map = color_map or [
            (1.0, 0.5, 1.0, 1.0),
            (1.0, 1.0, 0.5, 1.0),
            (0.5, 1.0, 1.0, 1.0),
        ]

    def draw(self, context):
        region = context.region
        rv3d = context.space_data.region_3d
        if not region or not rv3d:
            return

        points_2d = []
        for pt in self.points:
            co2d = view3d_utils.location_3d_to_region_2d(region, rv3d, pt)
            if co2d is None:
                return
            points_2d.append(co2d)

        num = len(self.points)
        if num == 0:
            return

        for start in range(0, num, self.group_size):
            group_pts = points_2d[start:start + self.group_size]
            if len(group_pts) >= 2:
                col_idx = start // self.group_size
                color = self.color_map[col_idx] if col_idx < len(self.color_map) else (1, 1, 1, 1)
                draw_dashed_line_2d(group_pts, color, dash_length=14, gap_length=10)

        for i, co2d in enumerate(points_2d):
            col_idx = i // self.group_size
            color = self.color_map[col_idx] if col_idx < len(self.color_map) else (1, 1, 1, 1)
            if self.active_idx == i:
                color = (1.0, 1.0, 1.0, 1.0)
            draw_circle_2d(co2d, 6, color, filled=True)
            draw_circle_2d(co2d, 8, color, filled=False)

    def pick_point(self, context, event, radius=12):
        region = context.region
        rv3d = context.space_data.region_3d
        mouse = (event.mouse_region_x, event.mouse_region_y)
        for idx, pt in enumerate(self.points):
            co2d = view3d_utils.location_3d_to_region_2d(region, rv3d, pt)
            if co2d and math.hypot(mouse[0] - co2d[0], mouse[1] - co2d[1]) < radius:
                return idx
        return None


# ---------------------------------------------------------------------------
# 绘制回调
# ---------------------------------------------------------------------------

def _draw_align(self, context):
    if context.region != getattr(self, "init_region", None):
        return
    self.drawer.draw(context)

    preview = getattr(self, '_preview_pt', None)
    if preview is not None:
        co2d = view3d_utils.location_3d_to_region_2d(
            context.region, context.region_data, preview)
        if co2d:
            num = len(self.drawer.points)
            col_idx = num // self.drawer.group_size
            color = self.drawer.color_map[col_idx] if col_idx < len(self.drawer.color_map) else (1, 1, 1, 1)
            preview_color = (color[0], color[1], color[2], 0.5)
            draw_circle_2d(co2d, 6, preview_color, filled=True)
            draw_circle_2d(co2d, 8, preview_color, filled=False)

    hud = getattr(self, '_hud_text', None)
    if hud:
        draw_hud_text(hud, context)


# ---------------------------------------------------------------------------
# 操作符
# ---------------------------------------------------------------------------

class BetterExperie_OT_ThreePointAlign(bpy.types.Operator):
    bl_idname = "better_experie.three_point_align"
    bl_label = "三点对齐"
    bl_description = (
        "通过三组对应点（6个点）计算空间变换矩阵，实现两套坐标系的精确对齐\n"
        "【左键】放置/拖动控制点（每两个点为一组，共三组）\n"
        "【左键双击】翻转同组两个点的顺序\n"
        "【B】切换自动吸附到顶点功能\n"
        "【S】切换缩放模式（位移+旋转+缩放 / 仅位移+旋转）\n"
        "【C】切换移动 / 复制\n"
        "【X】清空所有定位点\n"
        "【回车/右键】确认执行对齐\n"
        "【ESC】取消退出"
    )
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return is_supported(context)

    _handle = None
    _handle_view = None
    _timer = None
    _drag_idx = None
    _shift_snap = True
    _keep_scale = False
    _cached_mode = None

    def invoke(self, context, event):
        self._cached_editable_objects = []
        self._cached_selected_objects = []
        self._cached_bm_selection = {}

        self.snapper = RaraSnapper()
        self.snapper.build_cache(context, scope='ALL')

        self.drawer = ThreePointAlignDrawer(group_size=2)
        self._drag_idx = None
        self.drawer.active_idx = None
        self._preview_pt = None
        self._align_mode = 'MOVE'
        self.init_region = context.region
        self.initialize_selection_set(context)

        args = (self, context)
        self._handle = bpy.types.SpaceView3D.draw_handler_add(
            _draw_align, args, 'WINDOW', 'POST_PIXEL')
        self._handle_view = bpy.types.SpaceView3D.draw_handler_add(
            self._draw_preview_3d, (context,), 'WINDOW', 'POST_VIEW')
        self._timer = context.window_manager.event_timer_add(
            time_step=0.03, window=context.window)
        self._modal_border_handle = None
        add_modal_border(self, context)

        context.window_manager.modal_handler_add(self)
        self.update_header(context)
        context.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def update_header(self, context):
        pts = len(self.drawer.points)
        snap = "开" if self._shift_snap else "关"
        mode_name = "复制" if self._align_mode == 'DUPLICATE' else "移动"
        self._hud_text = (
            f"【三点对齐】点数: {pts}/6 | C: 模式切换 [{mode_name}] | 左键: 放置 | "
            f"B: 吸附({snap}) | S: 缩放 | X: 清空 | 回车: 确认 | ESC: 取消"
        )

    def modal(self, context, event):
        try:
            if event.type == 'TIMER':
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}

            if event.type == 'ESC' and event.value == 'PRESS':
                self.finish(context)
                return {'FINISHED'}

            if event.type == 'B' and event.value == 'PRESS':
                self._shift_snap = not self._shift_snap
                snap = "开启" if self._shift_snap else "关闭"
                self.report({'INFO'}, f"自动吸附：{snap}")
                self.update_header(context)
                return {'RUNNING_MODAL'}

            if event.type == 'S' and event.value == 'PRESS':
                self._keep_scale = not self._keep_scale
                mode = "位移+旋转" if self._keep_scale else "位移+旋转+缩放"
                self.report({'INFO'}, f"缩放模式：{mode}")
                self.update_header(context)
                return {'RUNNING_MODAL'}

            if event.type == 'C' and event.value == 'PRESS':
                self._align_mode = 'DUPLICATE' if self._align_mode == 'MOVE' else 'MOVE'
                mode_name = "复制" if self._align_mode == 'DUPLICATE' else "移动"
                self.report({'INFO'}, f"对齐模式：{mode_name}")
                self.update_header(context)
                return {'RUNNING_MODAL'}

            if event.type == 'X' and event.value == 'PRESS':
                self.drawer.points.clear()
                self._drag_idx = None
                self.drawer.active_idx = None
                self.update_header(context)
                self.report({'INFO'}, "已清空所有定位点")
                return {'RUNNING_MODAL'}

            if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
                idx = self.drawer.pick_point(context, event, radius=12)
                if idx is not None:
                    if is_double_click(0.3):
                        line_idx = idx // self.drawer.group_size
                        start = line_idx * self.drawer.group_size
                        if start + 1 < len(self.drawer.points):
                            self.drawer.points[start], self.drawer.points[start + 1] = \
                                self.drawer.points[start + 1], self.drawer.points[start]
                            self.report({'INFO'}, f"翻转第{line_idx + 1} 组点")
                        return {'RUNNING_MODAL'}
                    else:
                        self._drag_idx = idx
                        self.drawer.active_idx = idx
                        self._preview_pt = None
                else:
                    if len(self.drawer.points) < 6 and self._preview_pt is not None:
                        self.drawer.points.append(self._preview_pt)
                        self._drag_idx = len(self.drawer.points) - 1
                        self.drawer.active_idx = self._drag_idx
                        self._preview_pt = None
                        self.update_header(context)
                        self.report({'INFO'}, f"新增第{len(self.drawer.points)} 个点")
                    elif len(self.drawer.points) >= 6:
                        self.report({'WARNING'}, "已达最大点数（6个），请按X 清空")
                return {'RUNNING_MODAL'}

            if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
                self._drag_idx = None
                self.drawer.active_idx = None
                return {'RUNNING_MODAL'}

            if event.type == 'MOUSEMOVE':
                if self._drag_idx is not None:
                    if self._shift_snap:
                        new_pos = self.snapper.find_nearest(
                            context, event, snap_vertex=True, snap_half=True,
                            penetrate=context.space_data.shading.show_xray)
                        new_pos = new_pos[0] if new_pos else None
                    else:
                        _, new_pos, _ = ray_cast(context, event)
                    if new_pos is not None:
                        self.drawer.points[self._drag_idx] = new_pos
                else:
                    self.drawer.active_idx = self.drawer.pick_point(context, event)
                    if len(self.drawer.points) < 6:
                        if self._shift_snap:
                            result = self.snapper.find_nearest(
                                context, event, snap_vertex=True, snap_half=True,
                                penetrate=context.space_data.shading.show_xray)
                            self._preview_pt = result[0] if result else None
                        else:
                            _, self._preview_pt, _ = ray_cast(context, event)
                    else:
                        self._preview_pt = None
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}

            if event.type in {'RET', 'NUMPAD_ENTER', 'RIGHTMOUSE'} and event.value == 'PRESS':
                if len(self.drawer.points) == 6:
                    src = [self.drawer.points[i] for i in [0, 2, 4]]
                    dst = [self.drawer.points[i] for i in [1, 3, 5]]
                    mat = compute_3point_transform(src, dst, self._keep_scale)
                    self.restore_selection_set(context)

                    if self._align_mode == 'DUPLICATE':
                        duplicate_selection(context)
                    apply_transform(context, mat)

                    if self._align_mode == 'DUPLICATE':
                        self.report({'INFO'}, "三点对齐完成（复制模式）")
                    else:
                        self.report({'INFO'}, f"三点对齐完成（{context.mode}）")

                    self.finish(context)
                    return {'FINISHED'}
                else:
                    self.report({'WARNING'}, f"当前点数 {len(self.drawer.points)}/6，请继续添加点")
                    return {'RUNNING_MODAL'}

            return {'PASS_THROUGH'}

        except Exception as e:
            self.finish(context)
            self.report({'ERROR'}, f"三点对齐出错，已安全退出: {str(e)}")
            return {'CANCELLED'}

    def _draw_preview_3d(self, context):
        if context.region != getattr(self, "init_region", None):
            return
        if len(self.drawer.points) != 6:
            return

        depth = 'NONE' if context.space_data.shading.show_xray else 'LESS_EQUAL'

        src = [self.drawer.points[i] for i in [0, 2, 4]]
        dst = [self.drawer.points[i] for i in [1, 3, 5]]
        mat = compute_3point_transform(src, dst, self._keep_scale)

        if self._align_mode == 'DUPLICATE':
            original_lines = preview_lines(context, Matrix.Identity(4))
            if original_lines:
                draw_lines_3d(original_lines, (1.0, 0.6, 0.1, 0.4), 2.0, depth)

        moved_lines = preview_lines(context, mat)
        if moved_lines:
            draw_lines_3d(moved_lines, (1.0, 0.8, 0.0, 0.8), 2.0, depth)

    def finish(self, context):
        remove_modal_border(self)
        if self._handle:
            bpy.types.SpaceView3D.draw_handler_remove(self._handle, 'WINDOW')
            self._handle = None
        if self._handle_view:
            bpy.types.SpaceView3D.draw_handler_remove(self._handle_view, 'WINDOW')
            self._handle_view = None
        if getattr(self, '_timer', None):
            context.window_manager.event_timer_remove(self._timer)
            self._timer = None
        context.area.tag_redraw()

    # ---- 选择集快照 / 恢复（复制和变换前后要保持选择一致） ----

    def initialize_selection_set(self, context):
        self._cached_mode = context.mode
        self._cached_bm_selection.clear()
        self._cached_editable_objects.clear()
        self._cached_selected_objects.clear()

        if context.mode == 'EDIT_MESH':
            self._cached_editable_objects = list(context.editable_objects)
            for obj in self._cached_editable_objects:
                if obj.type == 'MESH' and obj.mode == 'EDIT':
                    bm = bmesh.from_edit_mesh(obj.data)
                    self._cached_bm_selection[obj] = (
                        [v.index for v in bm.verts if v.select],
                        [e.index for e in bm.edges if e.select],
                        [f.index for f in bm.faces if f.select],
                    )
        elif context.mode == 'OBJECT':
            self._cached_selected_objects = list(context.selected_objects)

    def restore_selection_set(self, context):
        if self._cached_mode == 'EDIT_MESH':
            for obj, (v_idx, e_idx, f_idx) in self._cached_bm_selection.items():
                if obj and obj.type == 'MESH' and obj.mode == 'EDIT':
                    bm = bmesh.from_edit_mesh(obj.data)
                    for v in bm.verts:
                        v.select = v.index in v_idx
                    for e in bm.edges:
                        e.select = e.index in e_idx
                    for f in bm.faces:
                        f.select = f.index in f_idx
                    bmesh.update_edit_mesh(obj.data, loop_triangles=False)
        elif self._cached_mode == 'OBJECT':
            bpy.ops.object.select_all(action='DESELECT')
            for obj in self._cached_selected_objects:
                if obj:
                    obj.select_set(True)


classes = (BetterExperie_OT_ThreePointAlign,)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
