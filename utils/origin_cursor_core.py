# SPDX-License-Identifier: GPL-3.0-or-later
"""原点与游标的核心计算。

来源：origin_cursor 插件的 ``core/`` 包（geometry / pose / resolvers / transformers /
preflight / edit_utils / mesh_probe / matrix_utils / curve_utils / circle_fit），
并入 Better_Experie 时压平成单模块，原模块间的 ``from . import xxx`` 改为直接调用。

约定：
* 这里全是纯函数或只读 bpy 数据，不注册任何东西、不产生 UI；
* 唯一的外部依赖是 numpy（geometry / circle_fit 用）；
* 原名冲突处做了改名，见每个函数的注释。

分节顺序即阅读顺序，函数间引用在运行时解析，不依赖定义先后。
"""

import math

import bmesh
import bpy
import numpy as np
from mathutils import Euler, Matrix, Quaternion, Vector


# ===========================================================================
# 一、姿态 Pose：位置 / 旋转 / 缩放三件套
# ===========================================================================

class Pose:
    """一个目标姿态。三个分量都是可选的，None = 不改。"""

    __slots__ = ("loc", "quat", "scale")

    def __init__(self, loc=None, quat=None, scale=None):
        self.loc = Vector(loc) if loc is not None else None
        self.quat = Quaternion(quat) if quat is not None else None
        self.scale = Vector(scale) if scale is not None else None

    def __repr__(self):
        return f"Pose(loc={self.loc}, quat={self.quat}, scale={self.scale})"

    def is_empty(self) -> bool:
        return self.loc is None and self.quat is None and self.scale is None


def scale_to_matrix(scale: Vector) -> Matrix:
    matrix = Matrix.Identity(4)
    for index in range(3):
        matrix[index][index] = scale[index]
    return matrix


def compose(original: Matrix, pose: Pose) -> Matrix:
    """把 pose 合并到原矩阵上：没指定的分量沿用原矩阵。"""
    loc = pose.loc.copy() if pose.loc is not None else original.translation.copy()
    quat = pose.quat.copy() if pose.quat is not None else original.to_quaternion()
    scale = pose.scale.copy() if pose.scale is not None else original.to_scale()
    return Matrix.Translation(loc) @ quat.to_matrix().to_4x4() @ scale_to_matrix(scale)


def set_object_rotation(obj, quat: Quaternion):
    """按物体自己的 rotation_mode 写回旋转（原来是什么类型就写回什么类型）。"""
    mode = obj.rotation_mode
    if mode == "QUATERNION":
        obj.rotation_quaternion = quat
    elif mode == "AXIS_ANGLE":
        axis, angle = quat.to_axis_angle()
        obj.rotation_axis_angle = (angle, axis.x, axis.y, axis.z)
    else:
        obj.rotation_euler = quat.to_euler(mode)


def average_quaternion(quats):
    """四元数平均：对 q qᵀ 求和取主特征向量。

    先把所有四元数翻到同一半球（q 与 -q 表示同一旋转），否则平均会抵消。
    """
    quats = [q.normalized() for q in quats if q is not None]
    if not quats:
        return None
    if len(quats) == 1:
        return quats[0].copy()

    reference = quats[0]
    aligned = []
    for quat in quats:
        aligned.append(quat if quat.dot(reference) >= 0
                       else Quaternion((-quat.w, -quat.x, -quat.y, -quat.z)))

    # 4x4 累加矩阵的主特征向量
    matrix = [[0.0] * 4 for _ in range(4)]
    for quat in aligned:
        values = (quat.w, quat.x, quat.y, quat.z)
        for row in range(4):
            for col in range(4):
                matrix[row][col] += values[row] * values[col]

    # 幂迭代求主特征向量（比引入 numpy 更轻）
    vector = [1.0, 0.0, 0.0, 0.0]
    for _ in range(32):
        result = [sum(matrix[row][col] * vector[col] for col in range(4))
                  for row in range(4)]
        length = sum(value * value for value in result) ** 0.5
        if length < 1e-12:
            return reference.copy()
        vector = [value / length for value in result]

    averaged = Quaternion(vector)
    if averaged.dot(reference) < 0:
        averaged = Quaternion((-averaged.w, -averaged.x, -averaged.y, -averaged.z))
    return averaged.normalized()


# ===========================================================================
# 二、矩阵工具（原 matrix_utils.py）
# ===========================================================================

def location_to_matrix(location: Vector) -> Matrix:
    return Matrix.Translation(location)


def rotation_to_matrix(rotation: Euler) -> Matrix:
    return rotation.to_matrix().to_4x4()


def from_x_z_vector_get_matrix(x: Vector, z: Vector) -> Matrix:
    """用「X 轴朝向」和「Z 轴朝向」拼一个旋转矩阵。

    Y 轴由 z × x 得出，再把 x 正交化，保证三轴严格正交。
    这是「对齐到活动项」时生成朝向的核心；x 与 z 平行时用一个任意垂直方向兜底。
    """
    y = z.cross(x)
    if y.length_squared < 1e-12:
        # 退化：x 与 z 共线，随便找一个与 z 不平行的轴来构造
        helper = Vector((1.0, 0.0, 0.0)) if abs(z.x) < 0.9 else Vector((0.0, 1.0, 0.0))
        y = z.cross(helper)
    if y.length_squared < 1e-12 or z.length_squared < 1e-12:
        return Matrix.Identity(4)

    y.normalize()
    z = z.normalized()
    x = y.cross(z)
    x.normalize()

    rot = Matrix.Identity(4)
    rot.col[0][:3] = x
    rot.col[1][:3] = y
    rot.col[2][:3] = z
    return rot


def is_parallel(a: Vector, b: Vector) -> bool:
    """两个方向是否平行（同向或反向），用于判断「两条相邻边是否共线」。"""
    if a.length == 0 or b.length == 0:
        return True
    return not ((math.pi - a.angle(b)) > 0.001)


def find_outlier(num_list):
    """找出列表里和邻居差得最远的那个值（用来挑「最长的相邻边」）。"""
    if len(num_list) <= 1:
        return None
    num_list.sort()
    diff_start = abs(num_list[1] - num_list[0])
    diff_end = abs(num_list[-1] - num_list[-2])
    return num_list[0] if diff_start > diff_end else num_list[-1]


def from_edit_bone_get_matrix(obj, bone) -> Matrix:
    """编辑骨骼模式下，按骨骼的选择状态取位置（整骨/骨尾/骨头）。"""
    om = obj.matrix_world.copy()
    rot = rotation_to_matrix(bone.matrix.to_euler())

    if bone.select:
        loc = bone.center
    elif bone.select_tail:
        loc = bone.tail
    elif bone.select_head:
        loc = bone.head
    else:
        loc = bone.center
    return om @ (location_to_matrix(loc) @ rot)


def from_pose_bone_get_matrix(obj, bone) -> Matrix:
    """姿态模式下的骨骼矩阵。

    注意：子骨骼的方向还没有对齐到父级，属于原实现遗留问题，这里保持原样。
    """
    om = obj.matrix_world.copy()
    rot = rotation_to_matrix(bone.matrix.to_euler())

    if bone.parent:
        parent_tail_loc = location_to_matrix(bone.parent.tail_local)
        return om @ (parent_tail_loc @ bone.matrix.to_4x4() @ rot)
    return om @ (location_to_matrix(bone.head)) @ rot


# ===========================================================================
# 三、曲线工具（原 curve_utils.py）
# ===========================================================================

def check_curve_select(curve) -> bool:
    """曲线是否至少选中了一个控制点。"""
    for spline in curve.splines:
        for point in spline.points:
            if point.select:
                return True
        for bp in spline.bezier_points:
            if bp.select_control_point:
                return True
    return False


def curve_target_matrix(obj, curve):
    """曲线的「到活动项」矩阵：位置取所选控制点中心，朝向沿曲线切线。

    原版直接用物体的欧拉角，曲线方向一变就对不上；这里用控制点/控制柄方向
    算切线，X 轴沿切线、Z 轴尽量朝上。
    """
    locations = []
    tangents = []

    for spline in curve.splines:
        for point in spline.points:
            if point.select:
                locations.append(point.co.to_3d())
        for bp in spline.bezier_points:
            if bp.select_control_point:
                locations.append(bp.co.copy())
                tangents.append(bp.handle_right - bp.co)

    if not locations:
        return None

    loc = Vector()
    for item in locations:
        loc += item
    loc /= len(locations)

    tangent = Vector()
    if tangents:
        for item in tangents:
            tangent += item
        tangent /= len(tangents)
    elif len(locations) > 1:
        tangent = locations[-1] - locations[0]

    if tangent.length_squared > 1e-12:
        rot = tangent.to_track_quat("X", "Z").to_matrix().to_4x4()
    else:
        rot = rotation_to_matrix(obj.matrix_world.to_euler())

    return location_to_matrix(obj.matrix_world @ loc) @ rot


# ===========================================================================
# 四、网格探针：从 bmesh 的选择里算出世界空间矩阵（原 mesh_probe.py）
# ===========================================================================

def selected_verts(bm):
    return [v for v in bm.verts if v.select]


def selected_edges(bm):
    return [e for e in bm.edges if e.select]


def selected_faces(bm):
    return [f for f in bm.faces if f.select]


def verts_mean(verts) -> Vector:
    """一组顶点的平均位置。"""
    loc = Vector()
    for v in verts:
        loc += v.co
    return loc / len(verts) if verts else loc


def verts_mean_loc_normal(verts):
    """一组顶点的平均位置和平均法线。"""
    if not verts:
        return Vector(), Vector((0.0, 0.0, 1.0))
    loc = Vector()
    normal = Vector()
    for v in verts:
        loc += v.co
        normal += v.normal
    count = len(verts)
    return loc / count, normal / count


def get_link_verts(elem, exclude=None):
    """取相邻顶点。"""
    exclude = exclude or ()
    if isinstance(elem, bmesh.types.BMVert):
        result = []
        for edge in elem.link_edges:
            other = edge.verts[0] if edge.verts[0] != elem else edge.verts[1]
            if other not in exclude:
                result.append(other)
        return result
    if isinstance(elem, bmesh.types.BMEdge):
        other = elem.verts[0] if elem.verts[0] not in exclude else elem.verts[1]
        return [other]
    return []


def edge_length(edge) -> float:
    return (edge.verts[0].co - edge.verts[1].co).length


def get_max_difference_length_link_vert(vert):
    """相邻顶点里，边长与其它边差得最远的那个——用来给奇怪拓扑定一个稳定方向。"""
    link = get_link_verts(vert)
    if not link:
        return None
    lengths = {edge_length(e): e for e in vert.link_edges}
    if len(lengths) == 1:
        return link[0]

    edge = lengths[find_outlier(list(lengths.keys()))]
    return edge.verts[0] if edge.verts[0] != vert else edge.verts[1]


def get_optimal_edge(face):
    """面里「最接近直角」的那条边，用来给单面选择定 X 轴。"""
    edge, min_diff = None, 1e9
    loops = list(face.loops)
    count = len(loops)
    for index, loop in enumerate(loops):
        nxt = loops[0] if index == count - 1 else loops[index + 1]
        diff = abs(loop.calc_angle() - nxt.calc_angle())
        if diff < min_diff:
            edge, min_diff = loop.edge, diff
    return edge


def from_vert_get_matrix(bm, obj_mat: Matrix):
    """顶点模式下的矩阵（支持 1 个或多个顶点）。"""
    verts = selected_verts(bm)
    if not verts:
        return None

    if len(verts) == 1:
        vert = verts[0]
        loc_mat = location_to_matrix(vert.co)
        link_edges = vert.link_edges
        link_faces = vert.link_faces

        if len(link_faces) == 0:
            # 只有边，没有面
            if len(link_edges) == 1:
                neighbour = get_link_verts(vert)[0]
                # 默认沿反方向；能找到第三个点就用它当 X 轴
                x = -vert.co
                third = get_link_verts(neighbour, exclude=[vert])
                if third:
                    x = vert.co - third[0].co
                z = neighbour.co - vert.co
                return obj_mat @ (loc_mat @ from_x_z_vector_get_matrix(x, z))

            if len(link_edges) == 2:
                a, b = get_link_verts(vert)[:2]
                va, vb = vert.co - a.co, vert.co - b.co
                if is_parallel(va, vb):
                    # 两条边共线：Z 用顶点法线，X 指向其中一边
                    return obj_mat @ (loc_mat @ from_x_z_vector_get_matrix(vert.normal, va))
                # 两条边不共线：临时造个三角面，用它的法线和中心定朝向
                tmp = bmesh.new()
                try:
                    tmp.verts.new(a.co)
                    tmp.verts.new(b.co)
                    tmp.verts.new(vert.co)
                    tmp.verts.ensure_lookup_table()
                    face = tmp.faces.new(tmp.verts)
                    tmp.faces.ensure_lookup_table()
                    tmp.normal_update()
                    x = verts_mean(tmp.verts) - vert.co
                    z = face.normal.copy()
                finally:
                    tmp.free()
                return obj_mat @ (loc_mat @ from_x_z_vector_get_matrix(x, z))

            # 3 条以上相邻边：法线平均当 Z，最长的边当 X
            target = get_max_difference_length_link_vert(vert)
            _, normal = verts_mean_loc_normal(get_link_verts(vert))
            x = (target.co - vert.co) if target else -vert.co
            return obj_mat @ (loc_mat @ from_x_z_vector_get_matrix(x, normal))

        if len(link_faces) == 1:
            z = vert.normal
            link = get_link_verts(vert)
            x = vert.co - link[0].co if link else -vert.co
            return obj_mat @ (loc_mat @ from_x_z_vector_get_matrix(x, z))

        # 其它情况：不做过多判断，取法线 + 差异最大的边
        z = vert.normal
        target = get_max_difference_length_link_vert(vert)
        x = (target.co - vert.co) if target else -vert.co
        return obj_mat @ (loc_mat @ from_x_z_vector_get_matrix(x, z))

    # 多个顶点：用选区中心，三点时用叉积求法线（共线则回退到顶点法线）
    loc, _ = verts_mean_loc_normal(verts)
    x = loc - verts[0].co
    if len(verts) == 3:
        v0, v1, v2 = verts[0].co, verts[1].co, verts[2].co
        z = (v1 - v0).cross(v2 - v0)
        if z.length_squared < 1e-12:
            z = verts[-1].normal
    else:
        z = verts[-1].normal
    return obj_mat @ (location_to_matrix(loc) @ from_x_z_vector_get_matrix(x, z))


def from_edge_get_matrix(bm, obj_mat: Matrix):
    """边模式下的矩阵。"""
    edges = selected_edges(bm)
    verts = selected_verts(bm)
    active = bm.select_history.active
    if not edges or not verts:
        return None

    if active is not None and len(edges) == 1:
        edge = edges[0]
        if not edge.link_faces:
            # 孤立边：只给位置，避免乱转
            loc, _ = verts_mean_loc_normal(list(edge.verts))
            return obj_mat @ location_to_matrix(loc)

        loc, _ = verts_mean_loc_normal(verts)
        to_a = loc - verts[0].co
        face_loc, _ = verts_mean_loc_normal(list(edge.link_faces[0].verts))
        to_b = loc - face_loc
        return obj_mat @ (location_to_matrix(loc) @ from_x_z_vector_get_matrix(to_b, to_a))

    if len(edges) == 2:
        a, b = edges
        if not a.link_faces and not b.link_faces:
            loc, _ = verts_mean_loc_normal([v for e in edges for v in e.verts])
            va, vb = a.verts
            # 用「中心到边的垂足」当 X 朝向
            from mathutils.geometry import intersect_point_line
            point, _ = intersect_point_line(loc, va.co, vb.co)
            return obj_mat @ (location_to_matrix(loc) @ from_x_z_vector_get_matrix(va.co - vb.co, point))

        loc, _ = verts_mean_loc_normal(verts)
        av, _ = verts_mean_loc_normal(list(a.verts))
        bl = loc - b.verts[0].co
        al = loc - av
        return obj_mat @ (location_to_matrix(loc) @ from_x_z_vector_get_matrix(bl, al))

    # 其它情况：选区中心 + 首尾顶点
    loc, _ = verts_mean_loc_normal(verts)
    x = loc - verts[0].co
    z = verts[-1].normal
    return obj_mat @ (location_to_matrix(loc) @ from_x_z_vector_get_matrix(x, z))


def from_face_get_matrix(bm, obj_mat: Matrix):
    """面模式下的矩阵。"""
    faces = selected_faces(bm)
    verts = selected_verts(bm)
    if not faces or not verts:
        return None

    if len(faces) == 1:
        face = faces[0]
        edge = get_optimal_edge(face)
        loc, _ = verts_mean_loc_normal(list(face.verts))
        edge_loc, _ = verts_mean_loc_normal(list(edge.verts))
        return obj_mat @ (location_to_matrix(loc)
                         @ from_x_z_vector_get_matrix(loc - edge_loc, face.normal))

    loc, _ = verts_mean_loc_normal(verts)
    return obj_mat @ (location_to_matrix(loc)
                     @ from_x_z_vector_get_matrix(faces[0].normal, faces[-1].normal))


def _safe_axis(vector, fallback=None):
    if vector is None or vector.length_squared < 1e-12:
        return Vector(fallback or (1.0, 0.0, 0.0))
    return vector


def _vert_matrix(vert, obj_mat: Matrix) -> Matrix:
    loc = location_to_matrix(vert.co)
    target = get_max_difference_length_link_vert(vert)
    x = (target.co - vert.co) if target is not None else -vert.co
    z = _safe_axis(vert.normal, (0.0, 0.0, 1.0))
    return obj_mat @ (loc @ from_x_z_vector_get_matrix(_safe_axis(x), z))


def _edge_matrix(edge, obj_mat: Matrix) -> Matrix:
    a, b = edge.verts
    loc = location_to_matrix((a.co + b.co) / 2.0)
    x = a.co - b.co
    normal = edge.link_faces[0].normal if edge.link_faces else getattr(edge, "normal", None)
    z = _safe_axis(normal, (0.0, 0.0, 1.0))
    return obj_mat @ (loc @ from_x_z_vector_get_matrix(_safe_axis(x), z))


def _face_matrix(face, obj_mat: Matrix) -> Matrix:
    loc, _ = verts_mean_loc_normal(list(face.verts))
    edge = get_optimal_edge(face)
    edge_loc, _ = verts_mean_loc_normal(list(edge.verts))
    return obj_mat @ (location_to_matrix(loc) @ from_x_z_vector_get_matrix(
        _safe_axis(loc - edge_loc), _safe_axis(face.normal, (0.0, 0.0, 1.0))))


def bmesh_element_matrix(elem, obj_mat: Matrix):
    """活动点 / 线 / 面各自的矩阵（位置 + 朝向）。

    原名 ``active_element_matrix``，与 edit_utils 里按 context 取矩阵的同名函数
    冲突，压平后改名为 bmesh_element_matrix。
    """
    if isinstance(elem, bmesh.types.BMVert):
        return _vert_matrix(elem, obj_mat)
    if isinstance(elem, bmesh.types.BMEdge):
        return _edge_matrix(elem, obj_mat)
    if isinstance(elem, bmesh.types.BMFace):
        return _face_matrix(elem, obj_mat)
    return None


def from_bmesh_active_select_get_matrix(bm, obj):
    """按当前选择算世界空间矩阵；什么都没选时返回 None。

    优先级：**活动元素**（点/线/面）> 单面 > 单边 > 单选择模式 > 多选择模式兜底。
    """
    obj_mat = obj.matrix_world.copy()

    active = bm.select_history.active
    if active is not None:
        matrix = bmesh_element_matrix(active, obj_mat)
        if matrix is not None:
            return matrix

    faces = selected_faces(bm)
    edges = selected_edges(bm)
    verts = selected_verts(bm)

    if len(faces) == 1:
        return from_face_get_matrix(bm, obj_mat)
    if len(edges) == 1:
        return from_edge_get_matrix(bm, obj_mat)

    select_mode = bm.select_mode
    if len(select_mode) == 1:
        if "VERT" in select_mode:
            return from_vert_get_matrix(bm, obj_mat)
        if "EDGE" in select_mode:
            return from_edge_get_matrix(bm, obj_mat)
        if "FACE" in select_mode:
            return from_face_get_matrix(bm, obj_mat)

    # 同时开了多种选择模式：退化成「选区中心 + 默认朝向」
    if verts:
        loc, _ = verts_mean_loc_normal(verts)
        return obj_mat @ location_to_matrix(loc)
    return None


# ===========================================================================
# 五、几何查询：顶点 / 几何中心 / 各种包围盒（原 geometry.py）
# ===========================================================================

# 体积太小时认为网格是开放的，质心退回中位点
_VOLUME_EPS = 1e-12


def local_vertices(obj):
    """物体局部空间的顶点（仅网格），形状 (n, 3)。"""
    if obj.type != "MESH":
        return None
    mesh = obj.data
    count = len(mesh.vertices)
    if not count:
        return None
    buffer = np.empty(count * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", buffer)
    return buffer.reshape(-1, 3)


def world_vertices(obj):
    """世界空间顶点（仅网格）。"""
    coords = local_vertices(obj)
    if coords is None:
        return None
    matrix = np.array(obj.matrix_world, dtype=np.float32)
    return coords @ matrix[:3, :3].T + matrix[:3, 3]


def bound_box_points(obj):
    """兜底：用 object.bound_box 的 8 个角点（世界空间）。"""
    matrix = obj.matrix_world
    return np.array([list(matrix @ Vector(corner)) for corner in obj.bound_box],
                    dtype=np.float32)


def _sample_points(obj):
    points = world_vertices(obj)
    if points is None or not len(points):
        points = bound_box_points(obj)
    return points


def median_point(obj) -> Vector:
    """顶点中位点（所有顶点坐标的平均）。"""
    points = _sample_points(obj)
    center = points.mean(axis=0)
    return Vector(float(v) for v in center)


def centroid_point(obj) -> Vector:
    """体积质心。网格用四面体分解；开放网格或非网格退回中位点。"""
    if obj.type != "MESH":
        return median_point(obj)

    mesh = obj.data
    if not len(mesh.polygons) or not len(mesh.vertices):
        return median_point(obj)

    coords = local_vertices(obj)
    mesh.calc_loop_triangles()
    if not len(mesh.loop_triangles):
        return median_point(obj)

    indices = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int32)
    mesh.loop_triangles.foreach_get("vertices", indices)
    triangles = coords[indices.reshape(-1, 3)]

    a, b, c = triangles[:, 0], triangles[:, 1], triangles[:, 2]
    det = np.einsum("ij,ij->i", a, np.cross(b, c))
    volume = det.sum() / 6.0

    if abs(volume) < _VOLUME_EPS:
        return median_point(obj)

    weighted = (a + b + c) / 4.0
    centroid = (weighted * (det / 6.0)[:, None]).sum(axis=0) / volume
    return obj.matrix_world @ Vector(float(v) for v in centroid)


def center_point(obj, center_type: str) -> Vector:
    return centroid_point(obj) if center_type == "CENTROID" else median_point(obj)


class BBox:
    """一个边界框：世界坐标 = origin + axes @ 框内坐标。"""

    __slots__ = ("origin", "axes", "min", "max")

    def __init__(self, origin: Vector, axes: Matrix, minimum: Vector, maximum: Vector):
        self.origin = origin
        self.axes = axes
        self.min = minimum
        self.max = maximum

    def to_world(self, point: Vector) -> Vector:
        return self.origin + (self.axes @ point)

    def center(self) -> Vector:
        return self.to_world((self.min + self.max) / 2.0)

    def point(self, target: str) -> Vector:
        """target: CENTER / POS_X / NEG_X / POS_Y / NEG_Y / POS_Z / NEG_Z"""
        middle = (self.min + self.max) / 2.0
        if target == "POS_X":
            return self.to_world(Vector((self.max.x, middle.y, middle.z)))
        if target == "NEG_X":
            return self.to_world(Vector((self.min.x, middle.y, middle.z)))
        if target == "POS_Y":
            return self.to_world(Vector((middle.x, self.max.y, middle.z)))
        if target == "NEG_Y":
            return self.to_world(Vector((middle.x, self.min.y, middle.z)))
        if target == "POS_Z":
            return self.to_world(Vector((middle.x, middle.y, self.max.z)))
        if target == "NEG_Z":
            return self.to_world(Vector((middle.x, middle.y, self.min.z)))
        return self.center()

    def rotation_quat(self) -> Quaternion:
        return self.axes.to_quaternion()


def _axes_from_rotation(matrix_world: Matrix) -> Matrix:
    """把物体矩阵里的旋转抽成 3x3（去掉缩放，保证正交）。"""
    quat = matrix_world.to_quaternion()
    return quat.to_matrix()


def bbox_world(obj) -> BBox:
    points = _sample_points(obj)
    minimum = Vector(float(v) for v in points.min(axis=0))
    maximum = Vector(float(v) for v in points.max(axis=0))
    return BBox(Vector((0.0, 0.0, 0.0)), Matrix.Identity(3), minimum, maximum)


def bbox_local(obj) -> BBox:
    """跟随物体自身轴向的包围盒。"""
    corners = bound_box_points(obj)
    inverse = obj.matrix_world.inverted_safe()
    local = np.array([list(inverse @ Vector(v)) for v in corners], dtype=np.float32)
    minimum = Vector(float(v) for v in local.min(axis=0))
    maximum = Vector(float(v) for v in local.max(axis=0))
    return BBox(obj.matrix_world.translation.copy(), _axes_from_rotation(obj.matrix_world),
                minimum, maximum)


def bbox_obb(obj) -> BBox:
    """SVD/PCA 最小包围盒（近似）：对顶点协方差做特征分解，用特征向量当轴。

    注意：这是「主轴包围盒」，不是数学意义上的最小体积 OBB——后者要凸包 +
    旋转卡壳，代价高很多。性能优先、允许近似。
    """
    points = _sample_points(obj).astype(np.float64)
    if len(points) < 3:
        return bbox_world(obj)

    origin = points.mean(axis=0)
    centered = points - origin
    covariance = centered.T @ centered / len(points)
    values, vectors = np.linalg.eigh(covariance)  # 升序

    order = np.argsort(values)[::-1]
    axes = vectors[:, order]
    # 保证右手系，避免旋转矩阵行列式为 -1
    if np.linalg.det(axes) < 0:
        axes[:, 2] *= -1.0

    projected = centered @ axes
    minimum = Vector(float(v) for v in projected.min(axis=0))
    maximum = Vector(float(v) for v in projected.max(axis=0))

    math_axes = Matrix((
        (axes[0][0], axes[0][1], axes[0][2]),
        (axes[1][0], axes[1][1], axes[1][2]),
        (axes[2][0], axes[2][1], axes[2][2]),
    ))
    return BBox(Vector(float(v) for v in origin), math_axes, minimum, maximum)


def bbox(obj, space: str) -> BBox:
    if space == "LOCAL":
        return bbox_local(obj)
    if space == "OBB":
        return bbox_obb(obj)
    return bbox_world(obj)


# ===========================================================================
# 六、圆拟合（原 circle_fit.py）
# ===========================================================================

_MIN_POINTS = 3


def fit_circle(points):
    """返回 (圆心, 平面法线)；拟合失败返回 None。

    步骤：PCA 定最佳拟合平面 → 投影到平面坐标 → 代数最小二乘解圆。
    """
    if len(points) < _MIN_POINTS:
        return None

    array = np.array([list(p) for p in points], dtype=np.float64)
    centroid = array.mean(axis=0)
    centered = array - centroid

    # 最佳拟合平面：协方差最小特征向量就是法线
    covariance = centered.T @ centered
    values, vectors = np.linalg.eigh(covariance)
    normal = vectors[:, 0]  # eigh 升序，最小的是法线
    if not np.isfinite(normal).all():
        return None

    # 平面内基向量
    helper = np.array([1.0, 0.0, 0.0])
    if abs(float(normal @ helper)) > 0.9:
        helper = np.array([0.0, 1.0, 0.0])
    u = np.cross(normal, helper)
    length = np.linalg.norm(u)
    if length < 1e-12:
        return None
    u /= length
    v = np.cross(normal, u)

    local = np.stack((centered @ u, centered @ v), axis=1)  # (n, 2)

    # x² + y² = 2cx·x + 2cy·y + k  → 最小二乘解 (cx, cy, k)
    design = np.stack((2.0 * local[:, 0], 2.0 * local[:, 1], np.ones(len(local))), axis=1)
    target = local[:, 0] ** 2 + local[:, 1] ** 2

    if np.linalg.matrix_rank(design) < 3:
        return None

    solution, *_ = np.linalg.lstsq(design, target, rcond=None)
    cx, cy = float(solution[0]), float(solution[1])
    radius = (cx * cx + cy * cy + float(solution[2])) ** 0.5

    if not np.isfinite(radius) or radius > 1e6 or radius < 1e-6:
        return None

    center = centroid + cx * u + cy * v
    return Vector(float(x) for x in center), Vector(float(x) for x in normal)


def plane_basis(normal: Vector):
    """给一个法线，返回平面内两个正交单位向量。"""
    normal = normal.normalized()
    helper = Vector((1.0, 0.0, 0.0))
    if abs(normal.dot(helper)) > 0.9:
        helper = Vector((0.0, 1.0, 0.0))
    u = normal.cross(helper).normalized()
    v = normal.cross(u).normalized()
    return u, v


# ===========================================================================
# 七、编辑模式辅助（原 edit_utils.py）
# ===========================================================================

# 能"移动所选几何"的模式
EDIT_GEOMETRY_MODES = {"EDIT_MESH", "EDIT_CURVE", "EDIT_SURFACE", "EDIT_ARMATURE", "POSE"}
# 所有编辑类模式（活动元素可能是点/线/面/骨骼）
EDIT_ALL_MODES = EDIT_GEOMETRY_MODES | {"EDIT_LATTICE"}


def edit_objects(context) -> list:
    """当前正在编辑的物体（多物体编辑时会有多个）。"""
    objects = [obj for obj in context.objects_in_mode
               if obj.type in {"MESH", "CURVE", "SURFACE", "ARMATURE"}]
    if objects:
        return objects
    active = context.active_object
    return [active] if active else []


def active_element_matrix(context):
    """活动点/线/面/骨骼的世界矩阵（含朝向）。取不到返回 None。"""
    obj = context.active_object
    if obj is None:
        return None

    if context.mode == "EDIT_MESH" and obj.type == "MESH":
        bm = bmesh.from_edit_mesh(obj.data)
        return from_bmesh_active_select_get_matrix(bm, obj)

    if context.mode in {"EDIT_CURVE", "EDIT_SURFACE"} and obj.type in {"CURVE", "SURFACE"}:
        return curve_target_matrix(obj, obj.data)

    if context.mode == "EDIT_ARMATURE" and obj.type == "ARMATURE":
        bone = obj.data.edit_bones.active
        return from_edit_bone_get_matrix(obj, bone) if bone else None

    if context.mode == "POSE":
        obj = context.pose_object or obj
        bone = obj.data.bones.active if obj.type == "ARMATURE" else None
        return from_pose_bone_get_matrix(obj, bone) if bone else None

    return None


def selected_points_world(context) -> list:
    """所选元素的世界坐标：网格顶点 / 曲线控制点 / 骨骼头。"""
    points = []
    for obj in edit_objects(context):
        matrix = obj.matrix_world

        if obj.type == "MESH" and context.mode == "EDIT_MESH":
            bm = bmesh.from_edit_mesh(obj.data)
            points.extend([matrix @ vert.co for vert in bm.verts if vert.select])

        elif obj.type in {"CURVE", "SURFACE"} and context.mode in {"EDIT_CURVE", "EDIT_SURFACE"}:
            for spline in obj.data.splines:
                for point in spline.points:
                    if point.select:
                        points.append(matrix @ point.co.to_3d())
                for bp in spline.bezier_points:
                    if bp.select_control_point:
                        points.append(matrix @ bp.co)
                    else:
                        if bp.select_left_handle:
                            points.append(matrix @ bp.handle_left)
                        if bp.select_right_handle:
                            points.append(matrix @ bp.handle_right)

        elif obj.type == "ARMATURE" and context.mode == "EDIT_ARMATURE":
            for bone in obj.data.edit_bones:
                if bone.select:
                    # 整根骨骼：取骨中心，和「原点→活动骨骼」的锚点一致
                    points.append(matrix @ bone.center)
                else:
                    if bone.select_head:
                        points.append(matrix @ bone.head)
                    if bone.select_tail:
                        points.append(matrix @ bone.tail)

        elif obj.type == "ARMATURE" and context.mode == "POSE":
            for pose_bone in obj.pose.bones:
                if pose_bone_selected(pose_bone):
                    points.append(pose_bone_head_world(obj, pose_bone))

    return points


def selection_center(context):
    """所选元素的世界平均位置。"""
    points = selected_points_world(context)
    if not points:
        return None
    total = Vector()
    for point in points:
        total += point
    return total / len(points)


def selection_normal(context):
    """活动元素的朝向（取活动元素矩阵的 Z 轴）。"""
    matrix = active_element_matrix(context)
    if matrix is None:
        return None
    normal = matrix.to_3x3().col[2]
    if normal.length < 1e-9:
        return None
    return normal.normalized()


def _transform_mesh(context, obj, local_delta: Matrix) -> bool:
    bm = bmesh.from_edit_mesh(obj.data)
    verts = [vert for vert in bm.verts if vert.select]
    if not verts:
        return False
    bmesh.ops.transform(bm, matrix=local_delta, verts=verts)
    bm.normal_update()
    bmesh.update_edit_mesh(obj.data, loop_triangles=True, destructive=False)
    return True


def _transform_curve_points(obj, local_delta: Matrix) -> bool:
    """控制点跟着手柄一起走；只选了手柄就只动手柄。"""
    touched = False
    for spline in obj.data.splines:
        for point in spline.points:
            if point.select:
                co = point.co.copy()
                moved = local_delta @ Vector((co.x, co.y, co.z))
                point.co = Vector((moved.x, moved.y, moved.z, co.w))
                touched = True

        for bp in spline.bezier_points:
            if bp.select_control_point:
                bp.co = local_delta @ bp.co
                bp.handle_left = local_delta @ bp.handle_left
                bp.handle_right = local_delta @ bp.handle_right
                touched = True
            else:
                if bp.select_left_handle:
                    bp.handle_left = local_delta @ bp.handle_left
                    touched = True
                if bp.select_right_handle:
                    bp.handle_right = local_delta @ bp.handle_right
                    touched = True

    if touched:
        obj.data.update_tag()
        obj.update_tag(refresh={"OBJECT", "DATA"})
    return touched


def _transform_all_curve_points(obj, local_delta: Matrix) -> bool:
    """变换曲线/曲面的全部控制点与手柄。

    编辑模式下 Curve.transform() 不会修改当前编辑会话的控制点，
    换原点时需要手动搬运全部几何，不能只处理选中的元素。
    """
    touched = False
    for spline in obj.data.splines:
        for point in spline.points:
            co = point.co.copy()
            moved = local_delta @ Vector((co.x, co.y, co.z))
            point.co = Vector((moved.x, moved.y, moved.z, co.w))
            touched = True

        for bp in spline.bezier_points:
            bp.co = local_delta @ bp.co
            bp.handle_left = local_delta @ bp.handle_left
            bp.handle_right = local_delta @ bp.handle_right
            touched = True

    if touched:
        obj.data.update_tag()
        obj.update_tag(refresh={"OBJECT", "DATA"})
    return touched


def _transform_bones(obj, local_delta: Matrix) -> bool:
    """编辑骨架：按选择状态分派。

    * 整根选中（`select`）→ 整骨平移（同时带走 roll）
    * 只选头端 → 只动 head，尾端不动（骨骼被拉长/转向）
    * 只选尾端 → 只动 tail，头端不动
    * 头尾都选但 `select` 为假 → 视作整骨平移
    """
    touched = False
    for bone in obj.data.edit_bones:
        whole = bone.select
        head_sel = bone.select_head
        tail_sel = bone.select_tail

        if not (whole or head_sel or tail_sel):
            continue

        if whole or (head_sel and tail_sel):
            bone.transform(local_delta)
        elif head_sel:
            bone.head = local_delta @ bone.head
        else:
            bone.tail = local_delta @ bone.tail
        touched = True
    return touched


def pose_bone_selected(pose_bone) -> bool:
    """姿态骨骼是否被选中。

    Blender 5.x 把选择状态放在 ``PoseBone.select``，旧版本在 ``Bone.select``，
    这里两个都认。
    """
    value = getattr(pose_bone, "select", None)
    if value is not None:
        return bool(value)
    bone = getattr(pose_bone, "bone", None)
    return bool(getattr(bone, "select", False))


def pose_bone_head_world(obj, pose_bone) -> Vector:
    """姿态骨骼的骨头世界坐标。"""
    return obj.matrix_world @ pose_bone.matrix.translation


def _transform_pose_bones(context, obj, local_delta: Matrix) -> bool:
    """姿态位移：改 pose bone 的最终矩阵，等价于给每根选中骨骼加一个位移。

    按层级由深到浅赋值，每根之后刷新一次：否则子级读到的还是父级旧的矩阵，
    位移量会被吃掉一部分。
    """
    bones = [pose_bone for pose_bone in obj.pose.bones if pose_bone_selected(pose_bone)]
    if not bones:
        return False

    def depth(pose_bone):
        level = 0
        parent = pose_bone.parent
        while parent is not None:
            level += 1
            parent = parent.parent
        return level

    # 先把目标矩阵全部快照下来：父骨骼一动，子骨骼会跟着动（FK），
    # 若按当前矩阵再叠加一次就会位移两倍。赋值是绝对的，所以快照能保证每根
    # 骨骼最终恰好移动 world_delta。
    targets = [(pose_bone, local_delta @ pose_bone.matrix.copy())
               for pose_bone in sorted(bones, key=depth)]

    for pose_bone, target in targets:
        pose_bone.matrix = target
        context.view_layer.update()
    return True


def transform_selection(context, world_delta: Matrix) -> int:
    """把所选几何按世界空间增量变换，返回处理的物体数。"""
    count = 0
    for obj in edit_objects(context):
        local_delta = obj.matrix_world.inverted_safe() @ world_delta @ obj.matrix_world

        if obj.type == "MESH" and context.mode == "EDIT_MESH":
            done = _transform_mesh(context, obj, local_delta)
        elif obj.type in {"CURVE", "SURFACE"}:
            done = _transform_curve_points(obj, local_delta)
        elif obj.type == "ARMATURE" and context.mode == "EDIT_ARMATURE":
            done = _transform_bones(obj, local_delta)
        elif obj.type == "ARMATURE" and context.mode == "POSE":
            done = _transform_pose_bones(context, obj, local_delta)
        else:
            done = False

        if done:
            count += 1

    context.view_layer.update()
    return count


# ===========================================================================
# 八、按物体类型搬运几何数据（原 transformers.py）
# ===========================================================================

class Unsupported(Exception):
    """该类型不支持换原点。"""


_HANDLERS = {}

# 没有几何数据可搬的类型：换原点 == 移动物体本身，只改矩阵就够
NO_DATA_TYPES = {"EMPTY", "CAMERA", "LIGHT", "LIGHT_PROBE", "SPEAKER", "SOUND"}


def register_type(type_name):
    """注册一个类型处理器（原 transformers.register，避免与 UI 的 register 混淆）。"""
    def wrapper(fn):
        _HANDLERS[type_name] = fn
        return fn
    return wrapper


def handler_for(obj):
    return _HANDLERS.get(obj.type)


def supports(obj) -> bool:
    return obj.type in _HANDLERS or obj.type in NO_DATA_TYPES


def apply(context, obj, delta: Matrix) -> None:
    if obj.type in NO_DATA_TYPES:
        return  # 数据为空，调用方只改矩阵

    handler = _HANDLERS.get(obj.type)
    if handler is None:
        raise Unsupported(f"{obj.type} 类型暂不支持换原点")
    handler(context, obj, delta)


def _data_transform(obj, delta: Matrix, **kwargs):
    """调用数据自带的 C 层 transform；没有时抛 Unsupported 让调用方退回。"""
    transform = getattr(obj.data, "transform", None)
    if transform is None:
        raise Unsupported(f"{obj.type} 的数据没有 transform()")
    transform(delta, **kwargs)
    obj.update_tag(refresh={"OBJECT", "DATA"})


@register_type("MESH")
def transform_mesh(context, obj, delta: Matrix):
    if context.mode == "EDIT_MESH" and context.edit_object == obj:
        bm = bmesh.from_edit_mesh(obj.data)
        bm.transform(delta)
        bm.normal_update()
        bmesh.update_edit_mesh(obj.data, loop_triangles=True, destructive=False)
        return

    try:
        # shape_keys=True 会把每个形状键一起搬走，避免激活形状键后模型跳走
        _data_transform(obj, delta, shape_keys=True)
    except Unsupported:
        bm = bmesh.new()
        try:
            bm.from_mesh(obj.data)
            bm.transform(delta)
            bm.normal_update()
            bm.to_mesh(obj.data)
        finally:
            bm.free()
        obj.data.update()


@register_type("CURVE")
def transform_curve(context, obj, delta: Matrix):
    if context.mode in {"EDIT_CURVE", "EDIT_SURFACE"}:
        _transform_all_curve_points(obj, delta)
        return
    _data_transform(obj, delta)


register_type("SURFACE")(transform_curve)


@register_type("ARMATURE")
def transform_armature(context, obj, delta: Matrix):
    if context.mode == "POSE":
        raise Unsupported("姿态模式下不支持换原点，请切回物体模式")

    if context.mode == "EDIT_ARMATURE" and context.edit_object == obj:
        for bone in obj.data.edit_bones:
            bone.transform(delta)
        return

    # 物体模式下 C 层 transform 会连骨骼的 head/tail/roll 一起处理
    _data_transform(obj, delta)


@register_type("META")
def transform_metaball(context, obj, delta: Matrix):
    _data_transform(obj, delta)


@register_type("GPENCIL")
def transform_grease_pencil(context, obj, delta: Matrix):
    try:
        for layer in obj.data.layers:
            for frame in layer.frames:
                for stroke in frame.strokes:
                    for point in stroke.points:
                        point.co = delta @ point.co
    except AttributeError as exc:
        raise Unsupported(f"蜡笔数据结构不支持（{exc}）") from exc


@register_type("GREASEPENCIL")
def transform_grease_pencil_v3(context, obj, delta: Matrix):
    data = obj.data
    layers = getattr(data, "layers", None)
    if not layers:
        raise Unsupported("新蜡笔没有可访问的图层")
    try:
        for layer in layers:
            for frame in layer.frames:
                for stroke in frame.strokes:
                    for point in stroke.points:
                        point.co = delta @ point.co
    except AttributeError as exc:
        raise Unsupported(f"新蜡笔数据结构不支持（{exc}）") from exc


def _make_unsupported(type_name, reason):
    def handler(context, obj, delta):
        raise Unsupported(reason)
    _HANDLERS[type_name] = handler


_make_unsupported("LATTICE", "晶格点坐标在 5.x 是只读的，无法通过 Python 写入")
_make_unsupported("FONT", "文本没有可变换的几何数据，换原点会打乱排字参数")
_make_unsupported("VOLUME", "体积数据没有可变换的顶点")


# ===========================================================================
# 九、变换前体检（原 preflight.py）
# ===========================================================================

# 行列式低于这个值就认为物体被压扁/缩放到 0
DEGENERATE_EPS = 1e-9


def check_object(obj):
    """检查物体本身是否适合做换原点，返回原因字符串或 None。

    三件事，任何一件不通过就跳过这个物体（而不是把网格改坏）：
    1. 矩阵退化：缩放里有 0 时逆矩阵会变成 1e8 量级；
    2. 多用户数据：链接复制的物体共享 Mesh，逐个变换会让数据被改两次；
    3. 类型不支持：交给 transformers 判断。
    """
    if obj is None:
        return "物体不存在"

    scale = obj.matrix_world.to_scale()
    determinant = obj.matrix_world.determinant()
    if any(abs(s) < DEGENERATE_EPS for s in scale) or abs(determinant) < DEGENERATE_EPS:
        return "物体缩放含 0，逆矩阵会溢出"

    if not supports(obj):
        return f"{obj.type} 类型暂不支持换原点"

    return None


def ensure_single_user(obj, auto: bool):
    """处理多用户数据。返回原因字符串表示需要跳过。"""
    data = getattr(obj, "data", None)
    if data is None or not hasattr(data, "users"):
        return None

    if data.users <= 1:
        return None

    if not auto:
        return f"数据被 {data.users} 个物体共用（可开启「自动单用户」）"

    try:
        obj.data = data.copy()
    except Exception:
        return f"数据被 {data.users} 个物体共用，且无法复制"
    return None


# ===========================================================================
# 十、目标解析：把「活动项 / 世界 / 游标 / 父级 / 中心 / 边界框」算成 Pose
#      （原 resolvers.py）
# ===========================================================================

def get_selected(context) -> list:
    """所选物体；没有则退回活动物体；仍没有则空列表。"""
    selected = [obj for obj in context.selected_objects]
    if selected:
        return selected
    active = context.active_object
    return [active] if active else []


def get_active(context):
    """活动物体；没有则退回所选里的第一个；仍没有则 None。"""
    active = context.active_object
    if active is not None:
        return active
    selected = list(context.selected_objects)
    return selected[0] if selected else None


def depth_of(obj) -> int:
    depth = 0
    parent = obj.parent
    while parent is not None:
        depth += 1
        parent = parent.parent
    return depth


def sort_by_depth(objects, child_first: bool) -> list:
    return sorted(objects, key=depth_of, reverse=child_first)


def pose_from_matrix(matrix: Matrix) -> Pose:
    return Pose(loc=matrix.translation, quat=matrix.to_quaternion(), scale=matrix.to_scale())


def active_pose(context):
    """活动项：物体模式下是活动物体；编辑模式下是活动点/线/面。

    编辑模式下取不到活动元素时，退到所选元素的平均中心（只有位置）。
    """
    if context.mode in EDIT_ALL_MODES:
        matrix = active_element_matrix(context)
        if matrix is not None:
            return pose_from_matrix(matrix)
        center = selection_center(context)
        if center is not None:
            return Pose(loc=center)

    active = get_active(context)
    if active is None:
        return None
    return pose_from_matrix(active.matrix_world)


def world_pose(context, use_active_rotation=False, use_active_scale=False) -> Pose:
    pose = Pose(loc=Vector((0.0, 0.0, 0.0)))
    if use_active_rotation or use_active_scale:
        active = get_active(context)
        if active is not None:
            active_matrix = active.matrix_world
            if use_active_rotation:
                pose.quat = active_matrix.to_quaternion()
            if use_active_scale:
                pose.scale = active_matrix.to_scale()
        else:
            # 没有活动物体时，"复用"没有来源，退回单位值
            if use_active_rotation:
                pose.quat = Quaternion()
            if use_active_scale:
                pose.scale = Vector((1.0, 1.0, 1.0))
    return pose


def cursor_pose(context, use_rotation=False) -> Pose:
    matrix = context.scene.cursor.matrix.copy()
    pose = Pose(loc=matrix.translation)
    if use_rotation:
        pose.quat = matrix.to_quaternion()
    return pose


def parent_pose(obj, use_rotation=False, use_scale=False) -> Pose:
    """父级原点；没有父级时用世界原点。"""
    parent = obj.parent
    if parent is None:
        pose = Pose(loc=Vector((0.0, 0.0, 0.0)))
        if use_rotation:
            pose.quat = Quaternion()
        if use_scale:
            pose.scale = Vector((1.0, 1.0, 1.0))
        return pose

    matrix = parent.matrix_world.copy()
    pose = Pose(loc=matrix.translation)
    if use_rotation:
        pose.quat = matrix.to_quaternion()
    if use_scale:
        pose.scale = matrix.to_scale()
    return pose


def first_parent_among_selected(context):
    """游标→父级：活动物体没有父级时，取所选里第一个带父级的。"""
    candidates = []
    active = get_active(context)
    if active is not None:
        candidates.append(active)
    candidates.extend(context.selected_objects)

    for obj in candidates:
        if obj is not None and obj.parent is not None:
            return obj.parent
    return None


def parent_pose_for_cursor(context) -> Pose:
    parent = first_parent_among_selected(context)
    if parent is None:
        return Pose(loc=Vector((0.0, 0.0, 0.0)))
    return Pose(loc=parent.matrix_world.translation)


def center_pose(obj, center_type: str) -> Pose:
    return Pose(loc=center_point(obj, center_type))


def bbox_pose(obj, space: str, target: str, mode: str) -> Pose:
    box = bbox(obj, space)
    pose = Pose()
    if mode in {"BOTH", "LOCATION"}:
        pose.loc = box.point(target)
    if mode in {"BOTH", "ROTATION"}:
        pose.quat = box.rotation_quat()
    return pose


def average_pose(context, use_rotation=False):
    """所选元素/物体的平均位置（可选平均旋转）。

    编辑模式：取所选顶点的平均位置，旋转用活动元素法线（没有则取物体平均旋转）。
    物体模式：取所选物体原点的平均位置。
    """
    if context.mode in EDIT_ALL_MODES:
        center = selection_center(context)
        if center is None:
            # 没有选中元素：宁可让调用方报"算不出目标位置"，也不要把游标悄悄搬到原点
            return None
        pose = Pose(loc=center)
        if use_rotation:
            normal = selection_normal(context)
            if normal is not None:
                pose.quat = normal.to_track_quat("Z", "Y")
            else:
                pose.quat = average_quaternion(
                    [obj.matrix_world.to_quaternion() for obj in edit_objects(context)])
        return pose

    objects = list(context.selected_objects)
    if not objects:
        return None

    loc = Vector()
    for obj in objects:
        loc += obj.matrix_world.translation
    loc /= len(objects)

    pose = Pose(loc=loc)
    if use_rotation:
        pose.quat = average_quaternion([obj.matrix_world.to_quaternion() for obj in objects])
    return pose
