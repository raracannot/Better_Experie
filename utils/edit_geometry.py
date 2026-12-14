# SPDX-License-Identifier: GPL-3.0-or-later
"""编辑模式下按类型分派的几何操作（三点对齐 / 编辑镜像共用）。

原来这些函数写在 ``ops/view3d/view3d_mesh_three_point_align.py`` 里，
加入编辑模式镜像后两个操作符都要用，抽到这里避免互相 import 操作符模块。

支持范围与限制：
    网格 / 曲线 / 曲面 / 骨架 / 融球
    晶格不支持（``LatticePoint.co`` 在 Blender 5.x 只读，Python 改不了点位置）
"""

import bmesh
import bpy
from mathutils import Matrix, Vector

# 三点对齐能工作的模式（EDIT_LATTICE 不在内）
SUPPORTED_MODES = {
    'OBJECT',
    'EDIT_MESH',
    'EDIT_CURVE',
    'EDIT_SURFACE',
    'EDIT_ARMATURE',
    'EDIT_METABALL',
}

# 仅编辑模式（编辑镜像用）
EDIT_MODES = SUPPORTED_MODES - {'OBJECT'}


def is_supported(context):
    """当前上下文能不能用这套几何操作（菜单与 poll 共用）。"""
    obj = context.active_object
    if obj is None:
        return False
    mode = context.mode
    if mode not in SUPPORTED_MODES:
        return False
    if mode == 'EDIT_MESH':
        return obj.type == 'MESH'
    if mode in {'EDIT_CURVE', 'EDIT_SURFACE'}:
        return obj.type in {'CURVE', 'SURFACE'}
    if mode == 'EDIT_ARMATURE':
        return obj.type == 'ARMATURE'
    if mode == 'EDIT_METABALL':
        return obj.type == 'META'
    return True


def curve_selected_points(obj):
    """曲线/曲面当前选中的控制点与手柄（世界空间）。"""
    points = []
    for spline in obj.data.splines:
        for point in spline.points:
            if point.select:
                points.append(obj.matrix_world @ point.co.to_3d())
        for bp in spline.bezier_points:
            if bp.select_control_point:
                points.append(obj.matrix_world @ bp.co)
            else:
                if bp.select_left_handle:
                    points.append(obj.matrix_world @ bp.handle_left)
                if bp.select_right_handle:
                    points.append(obj.matrix_world @ bp.handle_right)
    return points


def selection_point_sets(context):
    """返回每个物体一份世界空间点集；没有任何选中时返回空列表。"""
    mode = context.mode
    sets = []

    if mode == 'OBJECT':
        for obj in context.selected_objects:
            sets.append([obj.matrix_world @ Vector(c) for c in obj.bound_box])
        return sets

    if mode == 'EDIT_MESH':
        for obj in context.editable_objects:
            if obj.type != 'MESH' or obj.mode != 'EDIT':
                continue
            bm = bmesh.from_edit_mesh(obj.data)
            sets.append([obj.matrix_world @ v.co for v in bm.verts if v.select])
        return sets

    if mode in {'EDIT_CURVE', 'EDIT_SURFACE'}:
        for obj in context.editable_objects:
            if obj.type in {'CURVE', 'SURFACE'}:
                sets.append(curve_selected_points(obj))
        return sets

    if mode == 'EDIT_ARMATURE':
        for obj in context.editable_objects:
            if obj.type != 'ARMATURE':
                continue
            points = []
            for bone in obj.data.edit_bones:
                if bone.select or bone.select_head or bone.select_tail:
                    points.append(obj.matrix_world @ bone.head)
                    points.append(obj.matrix_world @ bone.tail)
            sets.append(points)
        return sets

    if mode == 'EDIT_METABALL':
        for obj in context.editable_objects:
            if obj.type != 'META':
                continue
            sets.append([obj.matrix_world @ e.co for e in obj.data.elements
                         if getattr(e, 'select', False)])
        return sets

    return sets


def bbox_of(points):
    """一组世界坐标点的包围盒，返回 (min, max) 或 None。"""
    if not points:
        return None
    min_v = Vector((min(p.x for p in points), min(p.y for p in points), min(p.z for p in points)))
    max_v = Vector((max(p.x for p in points), max(p.y for p in points), max(p.z for p in points)))
    return min_v, max_v


def _transform_metaball(context, mat):
    """融球元素没有走 transform_selection，单独处理。"""
    for obj in context.objects_in_mode:
        if obj.type != 'META':
            continue
        inv = obj.matrix_world.inverted_safe()
        for element in obj.data.elements:
            if getattr(element, 'select', False):
                element.co = inv @ (mat @ (obj.matrix_world @ element.co))


def apply_transform(context, mat):
    """把世界空间矩阵 mat 施加到当前选中的几何上。"""
    mode = context.mode
    if mode == 'OBJECT':
        for obj in context.selected_objects:
            obj.matrix_world = mat @ obj.matrix_world
        return
    if mode == 'EDIT_METABALL':
        _transform_metaball(context, mat)
        return
    # 网格 / 曲线 / 曲面 / 骨架：复用 Origin Cursor 的按类型分派
    from .origin_cursor_core import transform_selection
    transform_selection(context, mat)
    context.view_layer.update()


def duplicate_selection(context):
    """复制当前选中的几何（复制模式用）。"""
    mode = context.mode
    if mode == 'OBJECT':
        bpy.ops.object.duplicate(linked=False)
    elif mode == 'EDIT_MESH':
        bpy.ops.mesh.duplicate_move()
    elif mode in {'EDIT_CURVE', 'EDIT_SURFACE'}:
        bpy.ops.curve.duplicate()
    elif mode == 'EDIT_ARMATURE':
        bpy.ops.armature.duplicate()
    elif mode == 'EDIT_METABALL':
        # 融球编辑模式的复制叫 duplicate_metaelems（不是 duplicate）；
        # duplicate_move 会进入移动状态，不适合在模态里调用
        bpy.ops.mball.duplicate_metaelems()
