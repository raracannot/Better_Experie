# -*- coding: utf-8 -*-
"""原点和游标饼菜单：注册完整性 + 关键操作符真跑一遍。

这条用例只做三件事：
1. 17 个操作符和饼菜单类都注册成功；
2. 快捷键已注册但默认不启用（避免替用户抢占 Shift+S）；
3. 「原点到几何中心」真跑一次，验证几何搬运与世界位置不变。
"""

import bpy

EXPECTED_OPS = (
    "origin_to_active", "origin_to_world", "origin_to_cursor", "origin_to_parent",
    "origin_to_center", "origin_to_bbox",
    "cursor_to_active", "cursor_to_world", "cursor_to_origin", "cursor_to_parent",
    "cursor_to_center", "cursor_to_bbox",
    "move_to_cursor", "rotate_to_cursor",
    "cursor_to_circle", "move_edit_to_cursor", "move_edit_to_origin",
)

MENU_ID = "BETTER_EXPERIE_MT_origin_cursor_pie"


def _mesh_object(name, location=(0, 0, 0)):
    mesh = bpy.data.meshes.new(name + "_mesh")
    mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)])
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    obj.location = location
    bpy.context.scene.collection.objects.link(obj)
    return obj


def _select(objs):
    bpy.ops.object.select_all(action='DESELECT')
    for obj in objs:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = objs[0] if objs else None


def run(context):
    results = []

    # 1) 17 个操作符都注册
    missing = []
    for name in EXPECTED_OPS:
        op = getattr(getattr(bpy.ops, "better_experie", None), name, None)
        if op is None:
            missing.append(name)
    results.append({"name": "origin_cursor：17 个操作符注册", "ok": not missing,
                    "detail": f"缺失 {missing}"})

    # 2) 饼菜单类注册（Menu 注册后以 bl_idname 出现在 bpy.types.Menu 子类里）
    menu_cls = None
    for cls in bpy.types.Menu.__subclasses__():
        if getattr(cls, "bl_idname", "") == MENU_ID:
            menu_cls = cls
            break
    results.append({"name": "origin_cursor：饼菜单类注册", "ok": menu_cls is not None,
                    "detail": "" if menu_cls else "类不存在"})

    # 3) 快捷键已注册且默认关闭
    kc = bpy.context.window_manager.keyconfigs.addon
    km = kc.keymaps.get("3D View Generic") if kc else None
    found = []
    if km:
        for kmi in km.keymap_items:
            if kmi.idname != "wm.call_menu_pie":
                continue
            try:
                if getattr(kmi.properties, "name", "") == MENU_ID:
                    found.append(kmi)
            except Exception:
                pass
    ok_km = len(found) == 1 and not found[0].active
    results.append({"name": "origin_cursor：快捷键默认不启用", "ok": ok_km,
                    "detail": f"匹配 {len(found)} 条"})

    # 4) 各操作符 poll 不抛异常（返回 False 是正常的，抛异常才是 bug）
    broken = []
    for name in EXPECTED_OPS:
        op = getattr(getattr(bpy.ops, "better_experie", None), name, None)
        if op is None:
            continue
        try:
            op.poll()
        except Exception as exc:
            broken.append(f"{name}: {type(exc).__name__} {exc}")
    results.append({"name": "origin_cursor：poll 不抛异常", "ok": not broken,
                    "detail": str(broken[:3])})

    # 5) 真跑「原点到几何中心」：世界中心不变，矩阵原点落到中心
    obj = _mesh_object("BET_origin_center", (1.0, 2.0, 3.0))
    _select([obj])
    try:
        result = bpy.ops.better_experie.origin_to_center()
        expected = (1.0 + 1.0 / 3.0, 2.0 + 1.0 / 3.0, 3.0)
        origin = obj.matrix_world.translation
        ok_pos = all(abs(origin[i] - expected[i]) < 1e-4 for i in range(3))
        results.append({"name": "原点到几何中心：执行", "ok": result == {'FINISHED'},
                        "detail": str(result)})
        results.append({"name": "原点到几何中心：位置正确", "ok": ok_pos,
                        "detail": f"{tuple(round(v, 3) for v in origin)}"})
    except Exception as exc:
        results.append({"name": "原点到几何中心：执行", "ok": False, "detail": str(exc)})

    return results
