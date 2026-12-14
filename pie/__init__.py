# 饼菜单子包（原 origin_cursor 的 ui/pie.py）

import bpy
import importlib

# 坐标轴预览已移到 utils/axis_preview.py，由 utils 层统一注册，
# 这里只保留饼菜单本身。
MODULE_NAMES = [
    "origin_cursor_pie",
]
pie_module_list = [importlib.import_module(f".{name}", __package__) for name in MODULE_NAMES]


def register():
    for module in pie_module_list:
        if hasattr(module, "register"):
            module.register()


def unregister():
    for module in reversed(pie_module_list):
        if hasattr(module, "unregister"):
            module.unregister()


def update():
    unregister()
    for module in pie_module_list:  # 重载所有子模块
        importlib.reload(module)
    register()
