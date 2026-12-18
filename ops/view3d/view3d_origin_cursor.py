# SPDX-License-Identifier: GPL-3.0-or-later
"""原点与游标的单级饼菜单操作符（原 origin_cursor 的 ops/ 包）。

左半区换原点、右半区动游标、底部变换物体，全部动作都在一级饼里完成。

三种应用方式，对应三类动作：

    OriginAction   换原点：几何反变换 + 物体矩阵改到目标（几何世界位置不变）
    CursorAction   只动 3D 游标
    ObjectAction   动物体矩阵：几何跟着物体走（移动 / 旋转物体本身）

每个子类只声明「目标姿态从哪来」，其余（体检、多选、预览、报告）都在基类。

导入约定：核心算法全部在 utils/origin_cursor_core.py；坐标轴预览在 pie/preview.py，
因为 pie 包会反过来导入本模块的操作符，这里必须用函数内延迟导入避免循环。
"""

import bpy
from mathutils import Matrix, Quaternion, Vector

from ...utils.axis_preview import show_matrix
from ...utils.origin_cursor_core import (    DEGENERATE_EPS,
    EDIT_GEOMETRY_MODES,
    Pose,
    Unsupported,
    active_element_matrix,
    active_pose,
    apply as apply_geometry,
    average_pose,
    bbox_pose,
    center_pose,
    check_object,
    compose,
    cursor_pose,
    ensure_single_user,
    fit_circle,
    get_active,
    get_selected,
    parent_pose,
    parent_pose_for_cursor,
    pose_bone_head_world,
    selection_center,
    selected_points_world,
    sort_by_depth,
    transform_selection,
    world_pose,
)


def _show_preview(matrices):
    """坐标轴预览（utils.axis_preview 统一管理 handler 与淡出）。"""
    show_matrix(matrices)


def refresh_edit_mesh(context):
    """编辑网格下往返一次模式，强制刷新 bmesh 数据。"""
    if context.mode != "EDIT_MESH":
        return
    try:
        bpy.ops.object.mode_set(mode="OBJECT")
        context.view_layer.update()
        bpy.ops.object.mode_set(mode="EDIT")
    except RuntimeError:
        pass


def _auto_single_user():
    """自动单用户化：固定开启。

    链接复制的物体共享数据时，先复制一份再处理，否则数据会被改两次。
    这项不做成偏好开关（行为固定，避免用户误关后把共享网格改坏）。
    """
    return True


# ===========================================================================
# 基类
# ===========================================================================

class BaseAction(bpy.types.Operator):
    bl_options = {"REGISTER", "UNDO"}
    is_remember_matrix = False

    # ---- 子类实现 ----
    def get_shared_pose(self, context):
        """所有物体共用的目标姿态；返回 None 表示逐物体计算。"""
        return None

    def get_pose(self, context, obj):
        """逐物体的目标姿态。"""
        return None

    def order_objects(self, context, objects) -> list:
        """执行顺序；父级相关动作会按层级重排。"""
        return objects

    @classmethod
    def description(cls, context, properties):
        from bpy.app.translations import pgettext_iface

        return pgettext_iface(cls.bl_description or cls.bl_label)

    # ---- 公共流程 ----
    def invoke(self, context, event):
        bpy.ops.ed.undo_push(message=self.bl_label)
        if self.is_remember_matrix:
            refresh_edit_mesh(context)
            result = self.execute(context)
            refresh_edit_mesh(context)
            return result
        return self.execute(context)

    def report_result(self, done, skipped, unit="个物体"):
        if skipped and done:
            detail = "；".join(f"{name}({reason})" for name, reason in skipped[:4])
            self.report({"WARNING"}, f"完成 {len(done)} {unit}，跳过 {len(skipped)}：{detail}")
        elif skipped:
            detail = "；".join(f"{name}({reason})" for name, reason in skipped[:4])
            self.report({"WARNING"}, f"全部跳过：{detail}")
        elif done:
            self.report({"INFO"}, f"完成：{len(done)} {unit}")


class OriginAction(BaseAction):
    """换原点：几何留在原地，物体矩阵改到目标。"""

    def execute(self, context):
        # 先把 depsgraph 刷新到最新：用户刚改的 loc/rot/scale 可能还没反映到 matrix_world
        context.view_layer.update()
        objects = self.order_objects(context, get_selected(context))
        if not objects:
            self.report({"WARNING"}, "没有选中物体")
            return {"CANCELLED"}

        shared = self.get_shared_pose(context)
        done, skipped, preview = [], [], []
        auto = _auto_single_user()

        for obj in objects:
            pose = shared if shared is not None else self.get_pose(context, obj)
            if pose is None or pose.is_empty():
                skipped.append((obj.name, "算不出目标位置"))
                continue

            reason = check_object(obj)
            if reason:
                skipped.append((obj.name, reason))
                continue

            original = obj.matrix_world.copy()
            target = compose(original, pose)
            if abs(target.determinant()) < DEGENERATE_EPS:
                skipped.append((obj.name, "目标矩阵退化"))
                continue

            reason = ensure_single_user(obj, auto)
            if reason:
                skipped.append((obj.name, reason))
                continue

            try:
                delta = target.inverted_safe() @ original
                apply_geometry(context, obj, delta)
                obj.matrix_world = target
                done.append(obj)
                preview.append(target)
            except Unsupported as exc:
                skipped.append((obj.name, str(exc)))
            except Exception as exc:
                skipped.append((obj.name, f"{type(exc).__name__}: {exc}"))

        context.view_layer.update()
        if preview:
            _show_preview(preview)
        self.report_result(done, skipped)
        return {"FINISHED"} if done else {"CANCELLED"}


class CursorAction(BaseAction):
    """只动 3D 游标。"""

    def execute(self, context):
        pose = self.get_shared_pose(context)
        if pose is None or pose.is_empty():
            self.report({"WARNING"}, "算不出目标姿态")
            return {"CANCELLED"}

        cursor = context.scene.cursor
        cursor.matrix = compose(cursor.matrix, pose)
        context.view_layer.update()
        _show_preview([cursor.matrix.copy()])
        self.report({"INFO"}, "游标已更新")
        return {"FINISHED"}


class ObjectAction(BaseAction):
    """动物体矩阵：几何跟着物体走。"""

    def execute(self, context):
        # 先把 depsgraph 刷新到最新：用户刚改的 loc/rot/scale 可能还没反映到 matrix_world
        context.view_layer.update()
        objects = self.order_objects(context, get_selected(context))
        if not objects:
            self.report({"WARNING"}, "没有选中物体")
            return {"CANCELLED"}

        shared = self.get_shared_pose(context)
        done, skipped, preview = [], [], []

        for obj in objects:
            pose = shared if shared is not None else self.get_pose(context, obj)
            if pose is None or pose.is_empty():
                skipped.append((obj.name, "算不出目标姿态"))
                continue

            reason = check_object(obj)
            if reason:
                skipped.append((obj.name, reason))
                continue

            try:
                target = compose(obj.matrix_world, pose)
                obj.matrix_world = target
                done.append(obj)
                preview.append(target)
            except Exception as exc:
                skipped.append((obj.name, f"{type(exc).__name__}: {exc}"))

        context.view_layer.update()
        if preview:
            _show_preview(preview)
        self.report_result(done, skipped)
        return {"FINISHED"} if done else {"CANCELLED"}


# ===========================================================================
# 共用枚举
# ===========================================================================

CENTER_TYPES = [
    ("MEDIAN", "中位点", "所有顶点的平均位置"),
    ("CENTROID", "质心", "按体积计算的质心（开放网格会退回中位点）"),
]

BBOX_SPACES = [
    ("WORLD", "世界坐标轴", "与世界坐标轴对齐的包围盒"),
    ("LOCAL", "局部坐标轴", "与物体自身坐标轴对齐的包围盒"),
    ("OBB", "最小包围盒", "按顶点主成分算出的最小包围盒（近似）"),
]

BBOX_TARGETS = [
    ("CENTER", "中心", "包围盒中心"),
    ("POS_X", "+X 面中心", "包围盒 +X 侧面的中心"),
    ("NEG_X", "-X 面中心", "包围盒 -X 侧面的中心"),
    ("POS_Y", "+Y 面中心", "包围盒 +Y 侧面的中心"),
    ("NEG_Y", "-Y 面中心", "包围盒 -Y 侧面的中心"),
    ("POS_Z", "+Z 面中心", "包围盒 +Z 侧面的中心"),
    ("NEG_Z", "-Z 面中心（底部）", "包围盒底部中心"),
]

BBOX_MODES = [
    ("BOTH", "位置和朝向", "位置和朝向都对到包围盒"),
    ("LOCATION", "仅位置", "只移动原点位置"),
    ("ROTATION", "仅朝向", "只对齐朝向"),
]

FLOW_MODES = [
    ("CHILD_FIRST", "最子级优先", "从最子级往父级处理"),
    ("PARENT_FIRST", "最父级优先", "从最父级往子级处理"),
]


# ===========================================================================
# 左半区：换原点
# ===========================================================================

class OriginToActive(OriginAction):
    bl_idname = "better_experie.origin_to_active"
    bl_label = "原点到活动项"
    bl_description = "把物体原点移到活动项的位置；可选复用它的旋转、缩放"

    use_rotation: bpy.props.BoolProperty(
        name="复用旋转", default=False, description="同时复用活动项的旋转")
    use_scale: bpy.props.BoolProperty(
        name="复用缩放", default=False, description="同时复用活动项的缩放")

    def get_shared_pose(self, context):
        pose = active_pose(context)
        if pose is None:
            return None
        if not self.use_rotation:
            pose.quat = None
        if not self.use_scale:
            pose.scale = None
        return pose


class OriginToWorld(OriginAction):
    bl_idname = "better_experie.origin_to_world"
    bl_label = "原点到世界原点"
    bl_description = "把物体原点移到世界原点；可选复用活动项的旋转、缩放"

    use_rotation: bpy.props.BoolProperty(
        name="复用活动项旋转", default=False, description="朝向改用活动物体的旋转")
    use_scale: bpy.props.BoolProperty(
        name="复用活动项缩放", default=False, description="缩放改用活动物体的缩放")

    def get_shared_pose(self, context):
        return world_pose(context, self.use_rotation, self.use_scale)


class OriginToCursor(OriginAction):
    bl_idname = "better_experie.origin_to_cursor"
    bl_label = "原点到游标"
    bl_description = "把物体原点移到 3D 游标；可选让朝向对齐游标"

    use_rotation: bpy.props.BoolProperty(
        name="复用游标旋转", default=False, description="同时把朝向对齐到游标")

    def get_shared_pose(self, context):
        return cursor_pose(context, self.use_rotation)


class OriginToParent(OriginAction):
    bl_idname = "better_experie.origin_to_parent"
    bl_label = "原点到父级"
    bl_description = "把物体原点移到父级原点（没有父级则用世界原点）"

    use_rotation: bpy.props.BoolProperty(
        name="复用旋转", default=False, description="同时对齐父级的旋转")
    use_scale: bpy.props.BoolProperty(
        name="复用缩放", default=False, description="同时对齐父级的缩放")
    flow: bpy.props.EnumProperty(
        name="处理顺序", items=FLOW_MODES, default="CHILD_FIRST",
        description="多选且存在嵌套父子时的处理顺序")

    def get_pose(self, context, obj):
        return parent_pose(obj, self.use_rotation, self.use_scale)

    def order_objects(self, context, objects):
        return sort_by_depth(objects, child_first=self.flow == "CHILD_FIRST")


class OriginToCenter(OriginAction):
    bl_idname = "better_experie.origin_to_center"
    bl_label = "原点到几何中心"
    bl_description = "把各物体原点移到各自的几何中心"

    center_type: bpy.props.EnumProperty(
        name="中心类型", items=CENTER_TYPES, default="MEDIAN")

    def get_pose(self, context, obj):
        return center_pose(obj, self.center_type)


class OriginToBBox(OriginAction):
    bl_idname = "better_experie.origin_to_bbox"
    bl_label = "原点到边界框"
    bl_description = "把原点移到边界框的指定位置，并可对齐边界框的朝向"

    space: bpy.props.EnumProperty(
        name="坐标系", items=BBOX_SPACES, default="WORLD")
    target: bpy.props.EnumProperty(
        name="目标位置", items=BBOX_TARGETS, default="CENTER")
    mode: bpy.props.EnumProperty(
        name="模式", items=BBOX_MODES, default="BOTH")

    def get_pose(self, context, obj):
        return bbox_pose(obj, self.space, self.target, self.mode)


# ===========================================================================
# 右半区：游标
# ===========================================================================

class CursorToActive(CursorAction):
    bl_idname = "better_experie.cursor_to_active"
    bl_label = "游标到活动项"
    bl_description = "把游标移到活动项位置；可选复用它的旋转"

    use_rotation: bpy.props.BoolProperty(
        name="复用旋转", default=False, description="同时复用活动项的旋转")

    def get_shared_pose(self, context):
        pose = active_pose(context)
        if pose is None:
            return average_pose(context, use_rotation=self.use_rotation)
        if not self.use_rotation:
            pose.quat = None
        return Pose(loc=pose.loc, quat=pose.quat)


class CursorToWorld(CursorAction):
    bl_idname = "better_experie.cursor_to_world"
    bl_label = "游标到世界原点"
    bl_description = "把游标移回世界原点；可以分别选择是否归零位置、旋转"

    zero_location: bpy.props.BoolProperty(name="归零位置", default=True)
    zero_rotation: bpy.props.BoolProperty(name="归零旋转", default=True)

    def get_shared_pose(self, context):
        pose = Pose()
        if self.zero_location:
            pose.loc = Vector((0.0, 0.0, 0.0))
        if self.zero_rotation:
            pose.quat = Quaternion()
        return pose


class CursorToOrigin(CursorAction):
    bl_idname = "better_experie.cursor_to_origin"
    bl_label = "游标到物体原点"
    bl_description = "把游标移到所选物体的平均位置；可选平均它们的旋转"

    use_rotation: bpy.props.BoolProperty(
        name="平均旋转", default=False, description="把游标旋转设为所选物体旋转的平均值")

    def get_shared_pose(self, context):
        return average_pose(context, self.use_rotation)


class CursorToParent(CursorAction):
    bl_idname = "better_experie.cursor_to_parent"
    bl_label = "游标到父级"
    bl_description = "把游标移到活动物体的父级原点（没有则找所选里第一个带父级的）"

    def get_shared_pose(self, context):
        return parent_pose_for_cursor(context)


class CursorToCenter(CursorAction):
    bl_idname = "better_experie.cursor_to_center"
    bl_label = "游标到几何中心"
    bl_description = "把游标移到物体的几何中心"

    center_type: bpy.props.EnumProperty(
        name="中心类型", items=CENTER_TYPES, default="MEDIAN")

    def get_shared_pose(self, context):
        obj = get_active(context)
        if obj is None:
            return None
        return center_pose(obj, self.center_type)


class CursorToBBox(CursorAction):
    bl_idname = "better_experie.cursor_to_bbox"
    bl_label = "游标到边界框"
    bl_description = "把游标移到边界框的指定位置，并可对齐边界框的朝向"

    space: bpy.props.EnumProperty(
        name="坐标系", items=BBOX_SPACES, default="WORLD")
    target: bpy.props.EnumProperty(
        name="目标位置", items=BBOX_TARGETS, default="CENTER")
    mode: bpy.props.EnumProperty(
        name="模式", items=BBOX_MODES, default="BOTH")

    def get_shared_pose(self, context):
        obj = get_active(context)
        if obj is None:
            return None
        return bbox_pose(obj, self.space, self.target, self.mode)


# ===========================================================================
# 底部：变换物体
# ===========================================================================

class SnapToCursor(ObjectAction):
    bl_idname = "better_experie.snap_to_cursor"
    bl_label = "对齐选中项到游标"
    bl_description = "把所选物体的位置和/或旋转对齐到游标"

    align_location: bpy.props.BoolProperty(
        name="对齐位置", default=True, description="把所选物体的位置对齐到游标")
    align_rotation: bpy.props.BoolProperty(
        name="对齐旋转", default=True, description="把所选物体的旋转对齐到游标")

    def get_shared_pose(self, context):
        loc = context.scene.cursor.location.copy() if self.align_location else None
        # 用 cursor.matrix 取旋转：cursor 的 euler / quaternion 是两套独立存储
        quat = context.scene.cursor.matrix.to_quaternion() if self.align_rotation else None
        return Pose(loc=loc, quat=quat)


# ===========================================================================
# 编辑模式专用动作（原 edit_actions.py）
# ===========================================================================

class CursorToCircle(CursorAction):
    bl_idname = "better_experie.cursor_to_circle"
    bl_label = "游标到圆心"
    bl_description = "用所选顶点/控制点拟合一个圆，把游标放到圆心"

    align_rotation: bpy.props.BoolProperty(
        name="对齐圆平面", default=False,
        description="同时把游标的 Z 轴对齐圆所在平面的法线",
    )

    @classmethod
    def poll(cls, context):
        # 骨骼是一根根线，拟合圆没有意义
        return context.mode in {"EDIT_MESH", "EDIT_CURVE", "EDIT_SURFACE"}

    def get_shared_pose(self, context):
        points = selected_points_world(context)
        result = fit_circle(points) if points else None

        if result is None:
            # 退化不跳：退到所选质心，旋转不动
            center = selection_center(context)
            if center is None:
                return None
            return Pose(loc=center)

        center, normal = result
        pose = Pose(loc=center)
        if self.align_rotation:
            pose.quat = normal.to_track_quat("Z", "Y")
        return pose


class _MoveSelectionBase(BaseAction):
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        # 网格顶点 / 曲线控制点 / 骨架（编辑或姿态）都支持整体位移
        return context.mode in EDIT_GEOMETRY_MODES

    def start_point(self, context):
        """起点：活动元素中心，取不到则用所选平均中心。"""
        if context.mode == "POSE":
            obj = context.active_object
            if obj is not None and obj.type == "ARMATURE" and obj.data.bones.active is not None:
                pose_bone = obj.pose.bones[obj.data.bones.active.name]
                return pose_bone_head_world(obj, pose_bone)

        matrix = active_element_matrix(context)
        if matrix is not None:
            return matrix.translation.copy()
        return selection_center(context)

    def target_point(self, context):
        raise NotImplementedError

    def execute(self, context):
        context.view_layer.update()
        start = self.start_point(context)
        if start is None:
            self.report({"WARNING"}, "没有选中的几何元素")
            return {"CANCELLED"}

        target = self.target_point(context)
        if target is None:
            self.report({"WARNING"}, "算不出目标位置")
            return {"CANCELLED"}

        delta = Matrix.Translation(target - start)
        count = transform_selection(context, delta)
        if not count:
            self.report({"WARNING"}, "没有可变换的几何")
            return {"CANCELLED"}

        self.report({"INFO"}, f"已移动 {count} 个物体的所选几何")
        return {"FINISHED"}


class MoveEditToCursor(_MoveSelectionBase):
    bl_idname = "better_experie.move_edit_to_cursor"
    bl_label = "移动所选几何到游标"
    bl_description = "把所选几何整体移动，使活动元素落到游标位置"

    def target_point(self, context):
        return context.scene.cursor.location.copy()


class MoveEditToOrigin(_MoveSelectionBase):
    bl_idname = "better_experie.move_edit_to_origin"
    bl_label = "移动所选几何到原点"
    bl_description = "把所选几何整体移动，使活动元素落到物体原点"

    use_world_origin: bpy.props.BoolProperty(
        name="使用世界原点", default=False,
        description="改用世界原点作为终点，而不是物体原点",
    )

    def target_point(self, context):
        if self.use_world_origin:
            return Vector((0.0, 0.0, 0.0))
        obj = context.active_object
        return obj.matrix_world.translation.copy() if obj else None


# ===========================================================================

class_tuples = (
    OriginToActive,
    OriginToWorld,
    OriginToCursor,
    OriginToParent,
    OriginToCenter,
    OriginToBBox,
    CursorToActive,
    CursorToWorld,
    CursorToOrigin,
    CursorToParent,
    CursorToCenter,
    CursorToBBox,
    SnapToCursor,
    CursorToCircle,
    MoveEditToCursor,
    MoveEditToOrigin,
)

register_class, unregister_class = bpy.utils.register_classes_factory(class_tuples)


def register():
    register_class()


def unregister():
    unregister_class()
