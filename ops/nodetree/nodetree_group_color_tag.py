# 节点编辑器 → 所选群组节点的颜色标签

import bpy


# color_tag 的 enum_items 返回的是所有节点树类型的并集（17 项），
# 实际每种节点树只接受其中一部分（4.5 ~ 5.3 一致）。
COLOR_TAGS_BY_TREE_TYPE = {
    "ShaderNodeTree": (
        "NONE", "COLOR", "CONVERTER", "INPUT", "OUTPUT",
        "SCRIPT", "SHADER", "TEXTURE", "VECTOR",
    ),
    "GeometryNodeTree": (
        "NONE", "ATTRIBUTE", "COLOR", "CONVERTER", "GEOMETRY",
        "INPUT", "OUTPUT", "TEXTURE", "VECTOR",
    ),
    "CompositorNodeTree": (
        "NONE", "COLOR", "CONVERTER", "DISTORT", "FILTER",
        "INPUT", "MATTE", "OUTPUT", "TEXTURE", "VECTOR",
    ),
    "TextureNodeTree": (
        "NONE", "COLOR", "CONVERTER", "INPUT", "OUTPUT", "TEXTURE", "VECTOR",
    ),
}


def get_selected_group_nodes(context):
    if not _is_node_editor(context):
        return []
    return [
        node for node in getattr(context, "selected_nodes", ())
        if node.type == 'GROUP' and node.node_tree is not None
    ]


def _is_node_editor(context):
    space = getattr(context, "space_data", None)
    return (
        space is not None
        and space.type == 'NODE_EDITOR'
        and space.tree_type in COLOR_TAGS_BY_TREE_TYPE
    )


class BetterExperie_OT_SetNodeGroupColorTag(bpy.types.Operator):
    bl_idname = "better_experie.set_node_group_color_tag"
    bl_label = "设置群组颜色标签"
    bl_description = "设置选中群组节点的颜色标签"
    bl_options = {'REGISTER', 'UNDO'}

    color_tag: bpy.props.StringProperty()

    @classmethod
    def poll(cls, context):
        return bool(get_selected_group_nodes(context))

    def execute(self, context):
        nodes = get_selected_group_nodes(context)
        if not nodes:
            self.report({'WARNING'}, "未选中群组节点")
            return {'CANCELLED'}
        for node in nodes:
            node.node_tree.color_tag = self.color_tag
        area = getattr(context, "area", None)
        if area is not None:
            area.tag_redraw()
        return {'FINISHED'}


class BETTER_EXPERIE_MT_group_color_tag(bpy.types.Menu):
    bl_label = "颜色标签"
    bl_idname = "BETTER_EXPERIE_MT_group_color_tag"

    def draw(self, context):
        layout = self.layout
        space = getattr(context, "space_data", None)
        color_tags = COLOR_TAGS_BY_TREE_TYPE.get(getattr(space, "tree_type", ""), ())
        for item in bpy.types.NodeTree.bl_rna.properties["color_tag"].enum_items:
            if item.identifier not in color_tags:
                continue
            op = layout.operator(
                "better_experie.set_node_group_color_tag",
                text=bpy.app.translations.pgettext_iface(item.name),
            )
            op.color_tag = item.identifier


def draw_group_color_tag_menu(self, context):
    if not get_selected_group_nodes(context):
        return
    layout = self.layout
    layout.separator()
    layout.menu(BETTER_EXPERIE_MT_group_color_tag.bl_idname)


classes = (
    BetterExperie_OT_SetNodeGroupColorTag,
    BETTER_EXPERIE_MT_group_color_tag,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.NODE_MT_context_menu_show_hide_menu.append(draw_group_color_tag_menu)


def unregister():
    bpy.types.NODE_MT_context_menu_show_hide_menu.remove(draw_group_color_tag_menu)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
