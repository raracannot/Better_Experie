# SPDX-License-Identifier: GPL-3.0-or-later
"""Shift+S 饼菜单（单级，无二级菜单）。

物体模式 / 编辑网格模式共用一张饼，只有 3 个格子按模式替换（位置不变）：

    扇区        物体模式                编辑网格模式
    右中        游标→原点 / 游标→父级     游标→所选 / 游标→圆心
    下          移动→游标 / 旋转→游标     移动→游标 / 移动到原点

其余 11 个格子完全一致，所以切模式时手上位置不用重新记。
饼里的「游标→所选」直接调用 Better_Experie 已有的
``better_experie.cursor_to_selected``（带自动朝向与游标快照那套）。
"""

import bpy

from ..ops.view3d.view3d_origin_cursor import (
    CursorToActive,
    CursorToBBox,
    CursorToCenter,
    CursorToCircle,
    CursorToParent,
    CursorToWorld,
    MoveEditToCursor,
    MoveEditToOrigin,
    OriginToActive,
    OriginToBBox,
    OriginToCenter,
    OriginToCursor,
    OriginToParent,
    OriginToWorld,
    SnapToCursor,
)

# 「游标→所选」统一交给 Better_Experie 已有的游标工具
CURSOR_TO_SELECTED = "better_experie.cursor_to_selected"


def operator_checked(layout, idname, enabled=True, **kwargs):
    """poll 不通过就画成灰色，避免"点了报错"。"""
    module, name = idname.split(".")
    op = getattr(getattr(bpy.ops, module, None), name, None)
    if enabled and op is not None:
        try:
            enabled = bool(op.poll())
        except Exception:
            enabled = True

    if enabled:
        return layout.operator(idname, **kwargs)

    column = layout.column(align=True)
    column.enabled = False
    return column.operator(idname, **kwargs)


def _pair(layout, first, first_kwargs, second, second_kwargs):
    column = layout.column(align=True)
    column.scale_y = 1.25
    column.scale_x = 1.15
    operator_checked(column, first, **first_kwargs)
    operator_checked(column, second, **second_kwargs)


class BetterExperie_MT_OriginCursorPie(bpy.types.Menu):
    bl_label = "原点和游标"
    bl_idname = "BETTER_EXPERIE_MT_origin_cursor_pie"

    @classmethod
    def description(cls, context, properties):
        return "左半区：原点 · 右半区：游标 · 底部：变换"

    def draw(self, context):
        mode = context.mode
        is_edit = mode in {"EDIT_MESH", "EDIT_CURVE", "EDIT_SURFACE", "EDIT_ARMATURE", "POSE"}
        is_bone_edit = mode in {"EDIT_ARMATURE", "POSE"}
        # 姿态模式改不了物体原点（骨架数据要在编辑模式里搬），左半区整体置灰
        allow_origin = mode != "POSE"

        if is_bone_edit:
            active_label = "原点→活动骨骼"
            cursor_active_label = "游标→活动骨骼"
        elif mode in {"EDIT_CURVE", "EDIT_SURFACE"}:
            active_label = "原点→活动点"
            cursor_active_label = "游标→活动点"
        elif mode == "EDIT_MESH":
            active_label = "原点→活动元素"
            cursor_active_label = "游标→活动元素"
        else:
            active_label = "原点→活动项"
            cursor_active_label = "游标→活动项"

        pie = self.layout.menu_pie()

        # 左（0）
        _pair(pie,
              OriginToCursor.bl_idname,
              {"text": "原点→游标", "icon": "PIVOT_CURSOR", "enabled": allow_origin},
              OriginToParent.bl_idname,
              {"text": "原点→父级", "icon": "FILE_PARENT", "enabled": allow_origin})

        # 右（1）
        if is_bone_edit:
            _pair(pie,
                  CURSOR_TO_SELECTED,
                  {"text": "游标→所选", "icon": "BONE_DATA"},
                  CursorToParent.bl_idname,
                  {"text": "游标→父级", "icon": "FILE_PARENT"})
        elif is_edit:
            _pair(pie,
                  CURSOR_TO_SELECTED,
                  {"text": "游标→所选", "icon": "VERTEXSEL"},
                  CursorToCircle.bl_idname,
                  {"text": "游标→圆心", "icon": "MESH_CIRCLE"})
        else:
            _pair(pie,
                  CURSOR_TO_SELECTED,
                  {"text": "游标→原点", "icon": "OBJECT_ORIGIN"},
                  CursorToParent.bl_idname,
                  {"text": "游标→父级", "icon": "FILE_PARENT"})

        # 下（2）：变换
        column = pie.column(align=True)
        column.scale_y = 1.3
        column.scale_x = 1.15
        column.separator(factor=1.4)
        if is_edit:
            operator_checked(column, MoveEditToCursor.bl_idname,
                             text="移动→游标", icon="FORWARD")
            operator_checked(column, MoveEditToOrigin.bl_idname,
                             text="移动到原点", icon="OBJECT_ORIGIN")
        else:
            move_op = operator_checked(column, SnapToCursor.bl_idname,
                                       text="移动→游标", icon="FORWARD")
            move_op.align_location = True
            move_op.align_rotation = False
            rotate_op = operator_checked(column, SnapToCursor.bl_idname,
                                         text="旋转→游标", icon="FILE_REFRESH")
            rotate_op.align_location = False
            rotate_op.align_rotation = True

        # 上（3）：空
        pie.separator()

        # 左上（4）
        _pair(pie,
              OriginToActive.bl_idname,
              {"text": active_label, "icon": "PIVOT_ACTIVE", "enabled": allow_origin},
              OriginToWorld.bl_idname,
              {"text": "原点→世界", "icon": "WORLD", "enabled": allow_origin})

        # 右上（5）
        _pair(pie,
              CursorToActive.bl_idname,
              {"text": cursor_active_label, "icon": "PIVOT_ACTIVE"},
              CursorToWorld.bl_idname,
              {"text": "游标→世界", "icon": "WORLD"})

        # 左下（6）
        _pair(pie,
              OriginToCenter.bl_idname,
              {"text": "原点→几何中心", "icon": "PIVOT_MEDIAN", "enabled": allow_origin},
              OriginToBBox.bl_idname,
              {"text": "原点→边界框", "icon": "PIVOT_BOUNDBOX", "enabled": allow_origin})

        # 右下（7）
        _pair(pie,
              CursorToCenter.bl_idname,
              {"text": "游标→几何中心", "icon": "PIVOT_MEDIAN"},
              CursorToBBox.bl_idname,
              {"text": "游标→边界框", "icon": "PIVOT_BOUNDBOX"})


_classes = (BetterExperie_MT_OriginCursorPie,)

register_class, unregister_class = bpy.utils.register_classes_factory(_classes)


def register():
    register_class()


def unregister():
    unregister_class()
