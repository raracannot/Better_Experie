# SPDX-License-Identifier: GPL-3.0-or-later
"""三点对齐用到的数学与交互工具（原 Big_tools 的 utils/math_utils.py 精简版）。

只保留三件东西：
    ray_cast                  屏幕坐标 → 场景射线命中点
    compute_3point_transform  两组三点 → 4x4 变换矩阵（SVD / Kabsch）
    is_double_click           双击检测

注意 ``compute_3point_transform`` 的形参命名与调用顺序是相反的：
签名是 ``(dst_pts, src_pts)``，而调用方写的是 ``compute_3point_transform(src, dst)``。
方向语义靠这种“反着传”实现，改动顺序会让对齐方向反转。这里保留原样。
"""

import time

import bpy
from bpy_extras import view3d_utils
from mathutils import Matrix, Vector


def ray_cast(context, event):
    """屏幕鼠标位置 → 场景射线，返回 (物体, 命中点, 面索引)；未命中返回 (None, None, None)。"""
    region = context.region
    rv3d = context.space_data.region_3d
    depsgraph = context.evaluated_depsgraph_get()

    coord = event.mouse_region_x, event.mouse_region_y
    view_vector = view3d_utils.region_2d_to_vector_3d(region, rv3d, coord)
    ray_origin = view3d_utils.region_2d_to_origin_3d(region, rv3d, coord)

    hit, location, normal, index, hit_object, matrix = context.scene.ray_cast(
        depsgraph, ray_origin, view_vector.normalized())
    if hit:
        return hit_object, location, index
    return None, None, None


def compute_3point_transform(dst_pts, src_pts, keep_scale=False):
    """用两组三点求 4x4 变换矩阵（SVD 版 Kabsch）。

    参数顺序按原实现保留：第一个参数是“目标点组”，第二个是“源点组”，
    返回的矩阵把第二个点组映射到第一个点组。
    """
    import numpy as np

    if len(dst_pts) != 3 or len(src_pts) != 3:
        return Matrix.Identity(4)

    src = np.array([Vector(p).to_tuple() for p in src_pts], dtype=np.float64)
    dst = np.array([Vector(p).to_tuple() for p in dst_pts], dtype=np.float64)
    centroid_src = np.mean(src, axis=0)
    centroid_dst = np.mean(dst, axis=0)
    src_centered = src - centroid_src
    dst_centered = dst - centroid_dst

    dist_src = np.linalg.norm(src_centered[0] - src_centered[1])
    dist_dst = np.linalg.norm(dst_centered[0] - dst_centered[1])
    scale = dist_src / dist_dst if (dist_dst > 0 and not keep_scale) else 1.0
    dst_scaled = dst_centered * scale

    H = dst_scaled.T @ src_centered
    U, S, Vt = np.linalg.svd(H)
    R = Vt.T @ U.T

    if np.linalg.det(R) < 0:
        Vt[2, :] *= -1
        R = Vt.T @ U.T

    mat = Matrix.Identity(4)
    for i in range(3):
        for j in range(3):
            mat[i][j] = float(R[i, j]) * scale
    trans = Vector(centroid_src) - mat.to_3x3() @ Vector(centroid_dst)
    mat[0][3] = trans.x
    mat[1][3] = trans.y
    mat[2][3] = trans.z
    return mat


# 双击检测：模块级时间戳，同一时间只有一处双击逻辑在跑
_last_click_time = 0.0


def is_double_click(diff=0.3):
    global _last_click_time
    current_time = time.time()
    time_diff = current_time - _last_click_time
    _last_click_time = current_time
    return time_diff < diff
