# SPDX-License-Identifier: GPL-3.0-or-later
"""把「三点对齐」挂到两个变换菜单。

    VIEW3D_MT_transform_object  物体模式 > 物体 > 变换
    VIEW3D_MT_transform         编辑模式（网格 / 曲线 / 曲面 / 骨架 / 融球）> 变换

两个菜单共享 VIEW3D_MT_transform_base，但彼此没有继承关系，所以各 append 一次。
不支持的模式（晶格、姿态等）直接不画，避免出现「看得到点不动」的条目。
"""

import bpy

from ..ops.view3d.view3d_mesh_three_point_align import is_supported

_MENUS = ("VIEW3D_MT_transform_object", "VIEW3D_MT_transform")


def draw_three_point_align(self, context):
    if not is_supported(context):
        return
    layout = self.layout
    layout.separator()
    layout.operator("better_experie.three_point_align", text="三点对齐", icon="SNAP_ON")


def register():
    for name in _MENUS:
        menu = getattr(bpy.types, name, None)
        if menu is None:
            continue
        # 热重载时先摘再挂，避免重复追加
        try:
            menu.remove(draw_three_point_align)
        except Exception:
            pass
        menu.append(draw_three_point_align)


def unregister():
    for name in _MENUS:
        menu = getattr(bpy.types, name, None)
        if menu is None:
            continue
        try:
            menu.remove(draw_three_point_align)
        except Exception:
            pass


def update():
    unregister()
    register()
