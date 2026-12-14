# SPDX-License-Identifier: GPL-3.0-or-later
"""编辑模式镜像：按轴向 / 坐标系 / 轴心镜像选中的几何。

参考同目录的 ``view3d_obj_mirror.py``（物体模式镜像）设计：
* 镜像轴、坐标系、轴心三组参数完全一致；
* 复用它的镜像矩阵 ``build_mirror_transform`` 与坐标轴淡出反馈 ``show_axis_feedback``；
* 区别是操作对象从「整个物体」变成「编辑模式下选中的几何」，
  因此复制走 ``duplicate_selection``、变换走 ``apply_transform``（都来自 utils/edit_geometry）。

骨骼模式会在镜像后自动翻转左右命名（``armature.flip_names``）：
``_L``/``_R``、``.L``/``.R``、``Left``/``Right``、``hand_r`` 等都能识别。
复制模式下 ``armature.duplicate`` 会自动取消原骨骼选中、只选中新骨骼，
所以 ``flip_names`` 只会改名新骨骼。

晶格（EDIT_LATTICE）不在支持范围：``LatticePoint.co`` 在 Blender 5.x 只读。
"""

import bmesh
import bpy
import re
from mathutils import Matrix, Vector

from ...utils.edit_geometry import (
    EDIT_MODES,
    apply_transform,
    duplicate_selection,
    is_supported,
)
from .view3d_obj_mirror import BetterExperie_OT_ObjectMirror, show_axis_feedback

# 复用物体模式的镜像矩阵
_build_mirror_transform = BetterExperie_OT_ObjectMirror.build_mirror_transform

# Blender 为避重名自动加的 .001 后缀
_NUMBER_SUFFIX = re.compile(r"\.\d{3}$")


def _get_region_rv3d(context):
    region = getattr(context, "region", None)
    space = getattr(context, "space_data", None)
    rv3d = None
    if space is not None and getattr(space, "type", None) == 'VIEW_3D':
        rv3d = space.region_3d
    return region, rv3d


def _flip_selected_faces(context):
    """镜像后翻转选中面的绕序，让法线重新朝外。

    不用 ``normals_make_consistent``：它假设网格封闭，开放网格会被算错。
    这里只精确翻转选中的面，不动其他部分。
    """
    for obj in context.editable_objects:
        if obj.type != 'MESH' or obj.mode != 'EDIT':
            continue
        bm = bmesh.from_edit_mesh(obj.data)
        faces = [f for f in bm.faces if f.select]
        if not faces:
            continue
        bmesh.ops.reverse_faces(bm, faces=faces)
        bmesh.update_edit_mesh(obj.data, loop_triangles=True, destructive=False)


def _flip_bone_names(context):
    """镜像后翻转选中骨骼的左右命名。

    ``armature.duplicate`` 会先给新骨骼加 ``.001`` 避免重名，
    ``flip_names`` 会把这个后缀一起保留（``Bone_L.001`` → ``Bone_R.001``）。
    这里在翻转后再去掉后缀，前提是去掉后不会和现有骨骼重名。
    """
    try:
        bpy.ops.armature.flip_names()
    except Exception:
        return

    for obj in context.editable_objects:
        if obj.type != 'ARMATURE' or obj.mode != 'EDIT':
            continue
        existing = {b.name for b in obj.data.edit_bones if not b.select}
        for bone in obj.data.edit_bones:
            if not bone.select:
                continue
            match = _NUMBER_SUFFIX.search(bone.name)
            if match is None:
                continue
            base = bone.name[:match.start()]
            if base and base not in existing:
                bone.name = base
                existing.add(base)


class BetterExperie_OT_EditMirror(bpy.types.Operator):
    bl_idname = "better_experie.edit_mirror"
    bl_label = "镜像选中几何"
    bl_description = "以指定的坐标系和轴心，镜像编辑模式下选中的几何"
    bl_options = {'REGISTER', 'UNDO'}

    mirror_axis: bpy.props.EnumProperty(
        name="镜像轴向",
        description="选择进行镜像的轴向",
        items=[
            ('0', "X轴", "沿X轴镜像"),
            ('1', "Y轴", "沿Y轴镜像"),
            ('2', "Z轴", "沿Z轴镜像"),
        ],
        default='0'
    )

    coord_sys: bpy.props.EnumProperty(
        name="坐标系 (朝向)",
        description="决定镜像平面的旋转朝向",
        items=[
            ('GLOBAL', "全局坐标", "使用世界全局坐标系"),
            ('CURSOR', "3D游标", "使用3D游标的旋转朝向"),
            ('VIEW', "视图旋转", "使用当前视角的朝向"),
            None,
            ('LOCAL', "活动物体", "使用当前活动物体的旋转朝向"),
        ],
        default='CURSOR'
    )

    pivot_point: bpy.props.EnumProperty(
        name="镜像轴心 (位置)",
        description="决定镜像平面的中心位置",
        items=[
            ('GLOBAL', "全局原点", "以世界中心(0,0,0)为轴心"),
            ('CURSOR', "3D游标", "以3D游标的位置为轴心"),
            None,
            ('LOCAL', "活动物体", "以当前活动物体的位置为轴心"),
        ],
        default='CURSOR'
    )

    copy_mode: bpy.props.EnumProperty(
        name="操作方式",
        description="镜像后是否保留原几何",
        items=[
            ('DUPLICATE', "复制镜像", "复制选中的几何再镜像，原几何保留"),
            ('NONE', "原地镜像", "直接翻转选中的几何，不复制"),
        ],
        default='DUPLICATE'
    )

    flip_normals: bpy.props.BoolProperty(
        name="翻转法线",
        description="镜像后翻转选中面的绕序，避免法线朝内（仅网格有效）",
        default=True
    )

    @classmethod
    def poll(cls, context):
        if not is_supported(context):
            return False
        if context.mode not in EDIT_MODES:
            return False
        area = getattr(context, "area", None)
        return area is not None and area.type == 'VIEW_3D'

    def draw(self, context):
        layout = self.layout
        col = layout.column()

        col.prop(self, "mirror_axis")
        col.prop(self, "coord_sys")
        col.prop(self, "pivot_point")

        col.separator()
        col.prop(self, "copy_mode")

        if context.mode == 'EDIT_MESH':
            col.separator()
            col.prop(self, "flip_normals")

    def execute(self, context):
        context.view_layer.update()

        region, rv3d = _get_region_rv3d(context)
        if rv3d is None:
            self.report({'WARNING'}, "请在 3D 视口中使用")
            return {'CANCELLED'}

        active = context.active_object

        # ---- 坐标系朝向 ----
        if self.coord_sys == 'GLOBAL':
            orient_rot = Matrix.Identity(4)
        elif self.coord_sys == 'LOCAL':
            orient_rot = (active.matrix_world.to_3x3().to_4x4()
                          if active else Matrix.Identity(4))
        elif self.coord_sys == 'CURSOR':
            orient_rot = context.scene.cursor.matrix.to_3x3().to_4x4()
        else:  # VIEW
            orient_rot = rv3d.view_matrix.inverted().to_3x3().to_4x4()

        # ---- 轴心位置 ----
        if self.pivot_point == 'GLOBAL':
            pivot_loc = Vector((0.0, 0.0, 0.0))
        elif self.pivot_point == 'LOCAL':
            pivot_loc = (active.matrix_world.translation.copy()
                         if active else Vector((0.0, 0.0, 0.0)))
        else:  # CURSOR
            pivot_loc = context.scene.cursor.location.copy()

        t_mirror = _build_mirror_transform(pivot_loc, orient_rot, int(self.mirror_axis))

        # ---- 坐标轴淡出反馈（和物体模式镜像同一套） ----
        show_axis_feedback(pivot_loc, orient_rot, self.mirror_axis)

        # ---- 复制（可选）→ 变换 ----
        if self.copy_mode == 'DUPLICATE':
            duplicate_selection(context)
        apply_transform(context, t_mirror)

        # ---- 骨骼：自动翻转左右命名 ----
        if context.mode == 'EDIT_ARMATURE':
            _flip_bone_names(context)

        # ---- 网格：翻转选中面绕序，恢复法线朝外 ----
        if self.flip_normals and context.mode == 'EDIT_MESH':
            _flip_selected_faces(context)

        context.view_layer.update()
        self.report({'INFO'}, "镜像完成")
        return {'FINISHED'}


classes = (BetterExperie_OT_EditMirror,)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
