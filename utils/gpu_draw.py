# SPDX-License-Identifier: GPL-3.0-or-later
"""视口绘制工具（原 Big_tools 的 utils/gpu_utils.py 精简版）。

只保留三点对齐（以及后续同类模态工具）需要的那几个函数：
    线条 / 三角形 / 圆点 / 虚线 / 包围盒线框 / HUD 文字

约定：
* shader 惰性创建并缓存，不在每次 draw 里重新取；
* 每个绘制函数自己负责 gpu.state 的进入与恢复，调用方不用管；
* 这里全是绘制，没有任何注册逻辑。
"""

import math
import time

import blf
import gpu
from gpu_extras.batch import batch_for_shader
from mathutils import Vector

# 包围盒 12 条边（8 个角点的连接关系）
BBOX_EDGES = [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4),
              (0, 4), (1, 5), (2, 6), (3, 7)]

# 圆点半径（屏幕像素）
CIRCLE_POINT_RADIUS = 6
CIRCLE_POINT_OUTLINE = 8
# 圆的细分（实心用扇形，描边用 16 段）
CIRCLE_SEGMENTS = 24
CIRCLE_SEGMENTS_16 = 16

# 吸附预览点的颜色
COLOR_SNAP_PREVIEW = (0.2, 0.8, 1.0, 0.5)

_SHADER = None
_POLYLINE = None


def get_shader():
    """惰性创建统一颜色着色器（后台模式导入安全，仅在绘制时创建）。"""
    global _SHADER
    if _SHADER is None:
        _SHADER = gpu.shader.from_builtin('UNIFORM_COLOR')
    return _SHADER


def _get_polyline_shader():
    """粗线用的 POLYLINE 着色器；不支持时退回 UNIFORM_COLOR。"""
    global _POLYLINE
    if _POLYLINE is None:
        try:
            _POLYLINE = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
        except (ValueError, RuntimeError):
            _POLYLINE = get_shader()
    return _POLYLINE


CIRCLE_VERTS = [
    (math.cos(2 * math.pi * i / CIRCLE_SEGMENTS), math.sin(2 * math.pi * i / CIRCLE_SEGMENTS))
    for i in range(CIRCLE_SEGMENTS)
]
CIRCLE_VERTS_FAN = [(0.0, 0.0)] + CIRCLE_VERTS + [CIRCLE_VERTS[0]]

CIRCLE_VERTS_16 = [
    (math.cos(2 * math.pi * i / CIRCLE_SEGMENTS_16), math.sin(2 * math.pi * i / CIRCLE_SEGMENTS_16))
    for i in range(CIRCLE_SEGMENTS_16 + 1)
]


def make_bbox_wireframe(min_v, max_v, matrix=None):
    """把包围盒的 12 条边展开成 LINES 顶点列表。"""
    local = [
        Vector((min_v.x, min_v.y, min_v.z)), Vector((max_v.x, min_v.y, min_v.z)),
        Vector((max_v.x, max_v.y, min_v.z)), Vector((min_v.x, max_v.y, min_v.z)),
        Vector((min_v.x, min_v.y, max_v.z)), Vector((max_v.x, min_v.y, max_v.z)),
        Vector((max_v.x, max_v.y, max_v.z)), Vector((min_v.x, max_v.y, max_v.z)),
    ]
    if matrix:
        local = [matrix @ v for v in local]
    lines = []
    for a, b in BBOX_EDGES:
        lines.extend([local[a], local[b]])
    return lines


def draw_lines_3d(verts, color, line_width=2.0, depth_test='LESS_EQUAL'):
    if not verts:
        return
    shader = get_shader()
    gpu.state.blend_set('ALPHA')
    gpu.state.line_width_set(line_width)
    gpu.state.depth_test_set(depth_test)
    shader.bind()
    shader.uniform_float("color", color)
    batch = batch_for_shader(shader, 'LINES', {"pos": verts})
    batch.draw(shader)
    gpu.state.blend_set('NONE')
    gpu.state.line_width_set(1.0)
    gpu.state.depth_test_set('NONE')


def draw_tris_3d(verts, color, depth_test='LESS_EQUAL'):
    if not verts or len(verts) < 3:
        return
    shader = get_shader()
    gpu.state.blend_set('ALPHA')
    gpu.state.depth_test_set(depth_test)
    shader.bind()
    shader.uniform_float("color", color)
    batch = batch_for_shader(shader, 'TRIS', {"pos": verts})
    batch.draw(shader)
    gpu.state.blend_set('NONE')
    gpu.state.depth_test_set('NONE')


def draw_bbox_3d(min_v, max_v, color, matrix=None, line_width=2.0, depth_test='LESS_EQUAL'):
    draw_lines_3d(make_bbox_wireframe(min_v, max_v, matrix), color, line_width, depth_test)


def draw_lines_2d(verts, color, line_width=2.0, region=None):
    """屏幕空间线条。粗线走 POLYLINE 着色器（核心 profile 下 line_width 常常被忽略）。"""
    if not verts:
        return

    if line_width <= 1.0:
        shader = get_shader()
        shader.bind()
        shader.uniform_float("color", color)
        batch = batch_for_shader(shader, 'LINES', {"pos": verts})
        gpu.state.blend_set('ALPHA')
        batch.draw(shader)
        gpu.state.blend_set('NONE')
        return

    poly = _get_polyline_shader()
    if poly is get_shader():
        shader = get_shader()
        shader.bind()
        shader.uniform_float("color", color)
        batch = batch_for_shader(shader, 'LINES', {"pos": verts})
        gpu.state.blend_set('ALPHA')
        gpu.state.line_width_set(line_width)
        batch.draw(shader)
        gpu.state.line_width_set(1.0)
        gpu.state.blend_set('NONE')
        return

    if region is None:
        import bpy
        region = bpy.context.region
    poly.bind()
    poly.uniform_float("lineWidth", line_width)
    poly.uniform_float("color", color)
    poly.uniform_float("viewportSize", (region.width, region.height))
    batch = batch_for_shader(poly, 'LINES', {"pos": verts})
    gpu.state.blend_set('ALPHA')
    batch.draw(poly)
    gpu.state.blend_set('NONE')


def draw_circle_2d(center, radius, color, filled=False):
    """屏幕空间圆点。center 是 (x, y) 像素坐标。"""
    cx, cy = center[0], center[1]
    if filled:
        verts = [(cx + v[0] * radius, cy + v[1] * radius) for v in CIRCLE_VERTS_FAN]
        draw_type = 'TRI_FAN'
    else:
        verts = [(cx + v[0] * radius, cy + v[1] * radius) for v in CIRCLE_VERTS_16]
        draw_type = 'LINE_STRIP'

    shader = get_shader()
    shader.bind()
    shader.uniform_float("color", color)
    batch = batch_for_shader(shader, draw_type, {"pos": verts})
    gpu.state.blend_set('ALPHA')
    batch.draw(shader)
    gpu.state.blend_set('NONE')


def _dash_segment(a, b, offset, dash_length, gap_length, out_verts):
    vec = (b[0] - a[0], b[1] - a[1])
    length = math.hypot(vec[0], vec[1])
    if length == 0:
        return
    dir_x, dir_y = vec[0] / length, vec[1] / length
    pos = offset % (dash_length + gap_length)
    while pos < length:
        start_p = (a[0] + dir_x * pos, a[1] + dir_y * pos)
        end_pos = min(pos + dash_length, length)
        end_p = (a[0] + dir_x * end_pos, a[1] + dir_y * end_pos)
        if end_pos > pos:
            out_verts.extend([start_p, end_p])
        pos += dash_length + gap_length


def draw_dashed_line_2d(points, color, dash_length=10, gap_length=8):
    """沿着点列表画带动画偏移的虚线（首尾相连）。"""
    if len(points) < 2:
        return
    speed = 50
    offset = (time.time() * speed) % (dash_length + gap_length)

    all_verts = []
    for i in range(len(points) - 1):
        _dash_segment(points[i], points[i + 1], offset, dash_length, gap_length, all_verts)
    if len(points) > 2:
        _dash_segment(points[-1], points[0], offset, dash_length, gap_length, all_verts)

    if all_verts:
        draw_lines_2d(all_verts, color, line_width=4.0)


def draw_text_2d(text, position, color, size=16):
    font_id = 0
    blf.size(font_id, size)
    blf.color(font_id, *color)
    blf.position(font_id, position[0], position[1], 0)
    blf.draw(font_id, text)


def draw_hud_text(text, context, font_size=20, color=(1, 1, 1, 1)):
    """底部居中 HUD 文本，带阴影。"""
    if text is None:
        return
    font_id = 0
    blf.size(font_id, font_size)
    blf.enable(font_id, blf.SHADOW)
    blf.shadow(font_id, 3, 0.0, 0.0, 0.0, 0.8)
    tw, _ = blf.dimensions(font_id, text)
    blf.position(font_id, (context.region.width - tw) / 2, 30, 0)
    blf.color(font_id, *color)
    blf.draw(font_id, text)
    blf.disable(font_id, blf.SHADOW)
