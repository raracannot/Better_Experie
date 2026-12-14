# SPDX-License-Identifier: GPL-3.0-or-later
"""兼容 shim：坐标轴预览已移到 ``utils/axis_preview.py``。

保留这个模块只是为了让旧的 ``from ...pie.preview import show_matrix`` 仍然可用。
新代码请直接 ``from ...utils.axis_preview import show``。

注意：本模块不参与 pie 子包的注册/注销，handler 的生命周期由 utils 层统一管理。
"""

from ..utils.axis_preview import (  # noqa: F401
    AXIS_COLORS,
    clear,
    register,
    show,
    show_matrix,
    unregister,
)
