
# import os
import bpy
import importlib

# 子模块清单（供热重载刷新；新增 util 时请同步）
UTIL_MODULES = (
    "axis_preview",
    "clipboard_image",
    "compare_versions",
    "edit_geometry",
    "gpu_draw",
    "keymap_utils",
    "math_3point",
    "modal_border",
    "node_tree",
    "origin_cursor_core",
    "rara_snapper",
    "strips_utils",
    "transform_orientation",
    "camera_view_core",
    "select_direction",
    "uv_topology",
)

# ADDON_FOLDER = dirname(dirname(realpath(__file__)))
# BACKUPS_FOLDER = abspath(join(ADDON_FOLDER, "src", "backups"))
# BACKUPS_PREFERENCES_FILE = join(BACKUPS_FOLDER, "preferences")

def get_addon_name():
    from .. import __package__ as base_package
    from .. import __name__ as base_name
    return base_package or base_name
    
def get_pref():
    from .. import __package__ as base_package
    try:
        return bpy.context.preferences.addons[base_package].preferences
    except (KeyError, AttributeError):
        # 插件注册中途（重载/热更新）addons 集合可能尚未包含本包名
        return None


def register():
    from . import axis_preview
    from . import keymap_utils
    axis_preview.register()
    keymap_utils.register()


def unregister():
    from . import axis_preview
    from . import keymap_utils
    keymap_utils.unregister()
    axis_preview.unregister()


def update():
    # 先注销持有原生资源的模块（draw handler / timer），再 reload。
    # 否则 reload 会重置模块级变量，旧 handler 的引用就丢了，再也摘不掉，
    # 每热重载一次就泄漏一个空转 handler + 一个 timer。
    try:
        from . import axis_preview
        axis_preview.unregister()
    except Exception:
        pass

    # 热重载时刷新所有 util 子模块（register_module.update 会按序调用）
    for name in UTIL_MODULES:
        try:
            module = importlib.import_module(f".{name}", __package__)
            importlib.reload(module)
        except Exception:
            pass
