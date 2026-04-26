"""
SVGo! — Blender addon
Selected mesh / curve / text objects → flat SVG, with a tight bounding box and
configurable padding. Supports modifier evaluation, color override, and a
"FolderWork" mode that writes each Blender collection to its own subfolder.

Workflow:
  1. Lay your shapes flat on a single Z plane.
  2. Select the objects to export (or whole collections in the outliner).
  3. View3D ▸ Sidebar (N) ▸ SVGo! ▸ pick output folder ▸ Export
     or  File ▸ Export ▸ SVGo! (.svg)  for a one-shot file dialog.

Default mode (FolderWork OFF):
  Selected objects are merged into a single SVG written to
  <output folder>/<scene name>.svg.

FolderWork mode (FolderWork ON):
  Selected objects are grouped by their first non-master collection. Each
  collection becomes a subfolder under <output folder> and each object inside
  becomes its own <object name>.svg. Coplanarity is checked per collection so
  different logo variants can sit at different Z planes in the same scene.

Coplanarity rule:
  Within an export batch, all vertex world-Z values must agree within Z
  tolerance. The operator aborts with a list of offenders so you know what to
  flatten.

Color:
  Per-object: Principled BSDF Base Color → diffuse_color → viewport color →
  grey. Toggle "Override Fill" to use a single picked color for everything.
"""

bl_info = {
    "name": "SVGo!",
    "author": "Mounir Belahbib (ShAInyXYZ)",
    "version": (1, 5, 3),
    "blender": (3, 0, 0),
    "location": "View3D ▸ Sidebar ▸ SVGo!  /  File ▸ Export ▸ SVGo!",
    "description": "Export coplanar objects/collections as flat SVGs, with a reusable color palette. Always nests output in a per-object subfolder.",
    "category": "Import-Export",
}

EXPORTABLE_TYPES = {'MESH', 'CURVE', 'FONT', 'SURFACE', 'META'}
DEFAULT_COL_NAMES = {"Collection", "Scene Collection"}

import os
import bpy
from bpy.props import (
    StringProperty, FloatProperty, BoolProperty, FloatVectorProperty,
    PointerProperty, CollectionProperty, IntProperty,
)
from bpy.types import PropertyGroup, Operator, Panel
from bpy_extras.io_utils import ExportHelper


COPLANAR_TOL_DEFAULT = 1e-3


# ── geometry: evaluated mesh extraction ──────────────────────────────────────

def iter_eval_meshes(objects, depsgraph, apply_modifiers):
    """
    Yield (obj, mesh, world_matrix, cleanup_callable) for each exportable object.
    `cleanup_callable()` MUST be invoked once you're done with `mesh`.
    Skips objects with no mesh data (lights, cameras, empties, etc).
    """
    for obj in objects:
        if obj.type not in {'MESH', 'CURVE', 'FONT', 'SURFACE', 'META'}:
            continue
        if obj.type == 'MESH' and not apply_modifiers:
            yield obj, obj.data, obj.matrix_world.copy(), (lambda: None)
            continue
        eval_obj = obj.evaluated_get(depsgraph)
        try:
            mesh = eval_obj.to_mesh()
        except RuntimeError:
            continue
        if mesh is None or len(mesh.vertices) == 0:
            try:
                eval_obj.to_mesh_clear()
            except Exception:
                pass
            continue

        # Bind the cleanup so the closure captures eval_obj specifically.
        def _cleanup(eo=eval_obj):
            try:
                eo.to_mesh_clear()
            except Exception:
                pass

        yield obj, mesh, eval_obj.matrix_world.copy(), _cleanup


# ── coplanarity check ────────────────────────────────────────────────────────

def check_batch_coplanar(objects, depsgraph, apply_modifiers, tol):
    """Return (ok, message_or_None). Single global check across all `objects`."""
    if not objects:
        return False, "Nothing to export."
    all_z = []
    per_obj = []
    for obj, mesh, mw, cleanup in iter_eval_meshes(objects, depsgraph, apply_modifiers):
        zs = [(mw @ v.co).z for v in mesh.vertices]
        cleanup()
        if not zs:
            continue
        per_obj.append((obj.name, max(zs) - min(zs), min(zs), max(zs)))
        all_z.extend(zs)
    if not all_z:
        return False, "Selected objects have no usable geometry."
    span = max(all_z) - min(all_z)
    if span <= tol:
        return True, None
    bad = [t for t in per_obj if t[1] > tol or t[3] > min(all_z) + tol or t[2] < max(all_z) - tol]
    if not bad:
        bad = per_obj
    msg = (f"Not coplanar: world-Z spans {span:.4f}. "
           f"Offenders: " + ", ".join(f"{n} (Δz={dz:.4f})" for n, dz, _, _ in bad[:5]))
    if len(bad) > 5:
        msg += f", +{len(bad) - 5} more"
    return False, msg


# ── boundary loop tracing ────────────────────────────────────────────────────

def boundary_loops_xy(mesh, world_matrix):
    """Walk boundary edges (edges with one face) into closed loops of (x, y)."""
    if not mesh.polygons:
        return []
    edge_count = {}
    for poly in mesh.polygons:
        n = len(poly.vertices)
        for i in range(n):
            v1 = poly.vertices[i]
            v2 = poly.vertices[(i + 1) % n]
            e = (v1, v2) if v1 < v2 else (v2, v1)
            edge_count[e] = edge_count.get(e, 0) + 1
    boundary = [e for e, c in edge_count.items() if c == 1]
    if not boundary:
        return []
    adj = {}
    for e in boundary:
        v1, v2 = e
        adj.setdefault(v1, []).append((v2, e))
        adj.setdefault(v2, []).append((v1, e))

    used = set()
    loops = []
    for start_edge in boundary:
        if start_edge in used:
            continue
        v_start = start_edge[0]
        v_curr = v_start
        prev_edge = None
        loop_idx = []
        max_steps = len(boundary) + 2
        while max_steps > 0:
            max_steps -= 1
            loop_idx.append(v_curr)
            choice = None
            for v_other, edge in adj.get(v_curr, ()):
                if edge == prev_edge or edge in used:
                    continue
                choice = (v_other, edge)
                break
            if choice is None:
                break
            v_next, e_next = choice
            used.add(e_next)
            prev_edge = e_next
            v_curr = v_next
            if v_curr == v_start:
                break
        if len(loop_idx) >= 3:
            loop_xy = []
            for vi in loop_idx:
                w = world_matrix @ mesh.vertices[vi].co
                loop_xy.append((w.x, w.y))
            loops.append(loop_xy)
    return loops


def loops_to_path_d(loops, x_off, y_off, scale, svg_height):
    parts = []
    for loop in loops:
        if len(loop) < 3:
            continue
        x0, y0 = loop[0]
        sx = (x0 - x_off) * scale
        sy = svg_height - (y0 - y_off) * scale
        parts.append(f"M{sx:.3f} {sy:.3f}")
        for x, y in loop[1:]:
            sx = (x - x_off) * scale
            sy = svg_height - (y - y_off) * scale
            parts.append(f"L{sx:.3f} {sy:.3f}")
        parts.append("Z")
    return " ".join(parts)


# ── color ────────────────────────────────────────────────────────────────────

def to_hex(c):
    r = max(0, min(255, int(round(c[0] * 255))))
    g = max(0, min(255, int(round(c[1] * 255))))
    b = max(0, min(255, int(round(c[2] * 255))))
    return f"#{r:02x}{g:02x}{b:02x}"


def object_color(obj):
    if obj.type in {'MESH', 'CURVE', 'FONT', 'SURFACE', 'META'}:
        mats = getattr(obj.data, "materials", None)
        if mats and len(mats) and mats[0]:
            mat = mats[0]
            if mat.use_nodes and mat.node_tree:
                for node in mat.node_tree.nodes:
                    if node.type == 'BSDF_PRINCIPLED':
                        return to_hex(node.inputs['Base Color'].default_value)
            try:
                return to_hex(mat.diffuse_color)
            except Exception:
                pass
    try:
        return to_hex(obj.color)
    except Exception:
        return "#888888"


# ── bbox + svg writer ────────────────────────────────────────────────────────

def collect_object_paths(objects, depsgraph, apply_modifiers, override_color):
    """
    Build [(obj_name, path_d_inputs, color_hex), ...] where path_d_inputs is the
    list of loops in WORLD coords (deferred conversion so we can use a single
    bbox for all objects in the batch).
    Also returns the unioned (xs, ys) for bbox computation.
    """
    items = []
    xs, ys = [], []
    for obj, mesh, mw, cleanup in iter_eval_meshes(objects, depsgraph, apply_modifiers):
        loops = boundary_loops_xy(mesh, mw)
        cleanup()
        if not loops:
            continue
        for loop in loops:
            for x, y in loop:
                xs.append(x); ys.append(y)
        color = override_color if override_color else object_color(obj)
        items.append((obj.name, loops, color))
    return items, xs, ys


def write_svg(filepath, items, xs, ys, padding_pct, units_per_blender):
    if not items or not xs:
        raise ValueError("Nothing to write — no boundary geometry.")
    min_x, min_y = min(xs), min(ys)
    max_x, max_y = max(xs), max(ys)
    bw, bh = max_x - min_x, max_y - min_y
    if bw <= 0 or bh <= 0:
        raise ValueError("Bounding box is zero-sized.")
    pad_x = bw * padding_pct / 100.0
    pad_y = bh * padding_pct / 100.0
    bb_x0 = min_x - pad_x
    bb_y0 = min_y - pad_y
    bb_w = bw + 2 * pad_x
    bb_h = bh + 2 * pad_y

    scale = units_per_blender
    svg_w = bb_w * scale
    svg_h = bb_h * scale

    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'width="{svg_w:.3f}" height="{svg_h:.3f}" '
        f'viewBox="0 0 {svg_w:.3f} {svg_h:.3f}">',
        '  <!-- Generated by SVGo! (Blender addon) -->',
    ]
    for name, loops, color in items:
        d = loops_to_path_d(loops, bb_x0, bb_y0, scale, svg_h)
        safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in name)
        out.append(
            f'  <g id="{safe_id}">'
            f'<path d="{d}" fill="{color}" fill-rule="evenodd"/></g>'
        )
    out.append('</svg>')
    out.append('')
    os.makedirs(os.path.dirname(os.path.abspath(filepath)) or ".", exist_ok=True)
    with open(filepath, 'w', encoding='utf-8') as f:
        f.write("\n".join(out))


# ── helpers ──────────────────────────────────────────────────────────────────

def safe_filename(name):
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in name).strip("._") or "untitled"


def primary_collection(obj, scene):
    """First non-master collection the object belongs to. Falls back to '_loose'."""
    master = scene.collection
    for col in obj.users_collection:
        if col != master:
            return col.name
    return "_loose"


def get_active_collection(context):
    """Return the active layer collection's collection (skipping the scene master)."""
    alc = context.view_layer.active_layer_collection
    if alc is None:
        return None
    col = alc.collection
    if col == context.scene.collection:
        return None
    return col


def get_export_objects(context, use_active_collection):
    """Return (list_of_objects, error_msg). Honors the source-mode toggle."""
    if use_active_collection:
        col = get_active_collection(context)
        if col is None:
            return [], ("Pick a non-master collection in the outliner first "
                       "(or untick 'Use Active Collection').")
        objs = [o for o in col.all_objects if o.type in EXPORTABLE_TYPES]
        if not objs:
            return [], f"Active collection '{col.name}' has no exportable objects."
        return objs, None
    objs = [o for o in context.selected_objects if o.type in EXPORTABLE_TYPES]
    if not objs:
        return [], "Select at least one mesh / curve / text object."
    return objs, None


def best_combined_filename(context, source_objects, active_collection):
    """
    Pick the most meaningful filename stem for a combined-mode export.

    Priority:
      1. The active collection's name — only when Collection mode is on
         (i.e. the user explicitly chose to source from a collection).
      2. The active object's name — the conventional, hand-managed name
         that the palette suffix system writes to.
      3. First selected object's name (fallback if no active object).
      4. Scene name (last resort).

    NOTE: We deliberately do NOT walk `obj.users_collection` here. In default
    Selection mode the active object's name is the source of truth and must
    not be overruled by a collection it happens to belong to.
    """
    if active_collection and active_collection.name not in DEFAULT_COL_NAMES:
        return active_collection.name
    obj = context.active_object
    if obj and obj in source_objects:
        return obj.name
    if source_objects:
        return source_objects[0].name
    return context.scene.name


def open_path(path):
    try:
        bpy.ops.wm.path_open(filepath=path)
    except Exception:
        pass


def variant_filepath(parent_dir, stem, palette_names):
    """
    Resolve <parent_dir>/<base>/<stem>.svg, where <base> is the stem with any
    palette-color suffix stripped (e.g. "Chevron-Teal" → base "Chevron").
    Creates the subfolder. Color variants of the same shape stack neatly.
    """
    safe_stem = safe_filename(stem)
    base = _strip_palette_suffix(stem, palette_names) or stem
    safe_base = safe_filename(base)
    sub = os.path.join(parent_dir, safe_base)
    os.makedirs(sub, exist_ok=True)
    return os.path.join(sub, safe_stem + ".svg")


# ── core export ──────────────────────────────────────────────────────────────

def do_export(context, output_dir, *, use_active_collection, folder_work,
              override_fill, fill_color, padding_pct, units_per_blender,
              z_tol, apply_modifiers, open_after_export):
    """
    Main entry point shared by both the panel and dialog operators.
    Returns (status_set, message).
    """
    source_objs, err = get_export_objects(context, use_active_collection)
    if err:
        return {'CANCELLED'}, err

    if not output_dir:
        return {'CANCELLED'}, "Set an output folder first."
    output_dir = bpy.path.abspath(output_dir)
    os.makedirs(output_dir, exist_ok=True)

    active_col = get_active_collection(context) if use_active_collection else None
    depsgraph = context.evaluated_depsgraph_get()
    override = to_hex(fill_color) if override_fill else None
    palette_names = {e.name for e in context.scene.svgo.palette if e.name.strip()}

    written = []
    if folder_work:
        # Group by first non-master collection.
        groups = {}
        for o in source_objs:
            key = primary_collection(o, context.scene)
            groups.setdefault(key, []).append(o)
        # Validate coplanarity per-collection.
        for col_name, col_objs in groups.items():
            ok, msg = check_batch_coplanar(col_objs, depsgraph, apply_modifiers, z_tol)
            if not ok:
                return {'CANCELLED'}, f"[{col_name}] {msg}"
        # Write one SVG per object inside <output>/<collection>/<base>/<name>.svg.
        for col_name, col_objs in groups.items():
            sub = os.path.join(output_dir, safe_filename(col_name))
            os.makedirs(sub, exist_ok=True)
            for obj in col_objs:
                items, xs, ys = collect_object_paths(
                    [obj], depsgraph, apply_modifiers, override)
                if not items:
                    continue
                fp = variant_filepath(sub, obj.name, palette_names)
                try:
                    write_svg(fp, items, xs, ys, padding_pct, units_per_blender)
                    written.append(fp)
                except Exception as e:
                    return {'CANCELLED'}, f"Failed writing {fp}: {e}"
    else:
        # Combined SVG → <output>/<base>/<stem>.svg.
        ok, msg = check_batch_coplanar(source_objs, depsgraph, apply_modifiers, z_tol)
        if not ok:
            return {'CANCELLED'}, msg
        items, xs, ys = collect_object_paths(source_objs, depsgraph, apply_modifiers, override)
        if not items:
            return {'CANCELLED'}, "No boundary geometry found."
        stem = best_combined_filename(context, source_objs, active_col)
        fp = variant_filepath(output_dir, stem, palette_names)
        try:
            write_svg(fp, items, xs, ys, padding_pct, units_per_blender)
            written.append(fp)
        except Exception as e:
            return {'CANCELLED'}, f"Export failed: {e}"

    if open_after_export and written:
        target = written[0] if len(written) == 1 else output_dir
        open_path(target)

    summary = (f"SVGo! → {len(written)} file(s) in {output_dir}"
               + (f" ({len(written) - 1} more)" if len(written) > 1 else ""))
    return {'FINISHED'}, summary


# ── property group ───────────────────────────────────────────────────────────

class SVGOPaletteEntry(PropertyGroup):
    name: StringProperty(name="Name", default="Color")
    color: FloatVectorProperty(
        name="Color", subtype='COLOR_GAMMA', size=3,
        default=(0.5, 0.5, 0.5), min=0.0, max=1.0,
    )


class SVGOProperties(PropertyGroup):
    output_folder: StringProperty(
        name="Output Folder",
        description="Where SVGs are written. Relative paths are resolved against the .blend.",
        default="//", subtype='DIR_PATH',
    )
    use_active_collection: BoolProperty(
        name="Use Active Collection",
        description="Export every object inside the outliner's active collection instead of the viewport selection. "
                    "Saves you from manually selecting each object.",
        default=False,
    )
    folder_work: BoolProperty(
        name="FolderWork (group by collection)",
        description="When ON, each collection becomes a subfolder; each object inside becomes its own SVG.",
        default=False,
    )
    override_fill: BoolProperty(
        name="Override Fill Color",
        description="Use a single color for every object instead of per-material color.",
        default=False,
    )
    fill_color: FloatVectorProperty(
        name="Fill Color",
        subtype='COLOR_GAMMA', size=3,
        default=(0.5, 0.5, 0.5), min=0.0, max=1.0,
    )
    padding: FloatProperty(
        name="Padding %",
        description="Bounding-box padding as a percentage of bbox size.",
        default=3.0, min=0.0, max=50.0, soft_max=20.0, subtype='PERCENTAGE',
    )
    units_per_blender: FloatProperty(
        name="SVG units / Blender unit",
        description="Pixels per Blender unit. 100 = 1 m → 100 px.",
        default=100.0, min=1.0, max=10000.0,
    )
    z_tolerance: FloatProperty(
        name="Z tolerance",
        description="Vertex world-Z values within this distance are treated as coplanar.",
        default=COPLANAR_TOL_DEFAULT, min=0.0, max=1.0, precision=5,
    )
    apply_modifiers: BoolProperty(
        name="Apply modifiers",
        description="Evaluate modifiers (Boolean cut-outs, Mirror, Subdiv, etc.) before extracting geometry.",
        default=True,
    )
    open_after_export: BoolProperty(
        name="Open after export",
        description="Open the SVG (or output folder if multiple) when done.",
        default=False,
    )
    palette: CollectionProperty(type=SVGOPaletteEntry)
    palette_index: IntProperty(default=0)


# ── operators ────────────────────────────────────────────────────────────────

class SVGO_OT_export_panel(Operator):
    """Export using the values set in the SVGo! sidebar panel."""
    bl_idname = "svgo.export_panel"
    bl_label = "Export"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        p = getattr(context.scene, "svgo", None)
        if p and p.use_active_collection:
            return get_active_collection(context) is not None
        return any(o.type in EXPORTABLE_TYPES for o in context.selected_objects)

    def execute(self, context):
        p = context.scene.svgo
        status, msg = do_export(
            context,
            p.output_folder,
            use_active_collection=p.use_active_collection,
            folder_work=p.folder_work,
            override_fill=p.override_fill,
            fill_color=p.fill_color,
            padding_pct=p.padding,
            units_per_blender=p.units_per_blender,
            z_tol=p.z_tolerance,
            apply_modifiers=p.apply_modifiers,
            open_after_export=p.open_after_export,
        )
        self.report({'INFO' if 'FINISHED' in status else 'ERROR'}, msg)
        return status


class SVGO_OT_export_dialog(Operator, ExportHelper):
    """One-shot file dialog export. Uses defaults from the panel where set."""
    bl_idname = "svgo.export_dialog"
    bl_label = "Export Selected as SVG"
    bl_options = {'REGISTER'}

    filename_ext = ".svg"
    filter_glob: StringProperty(default="*.svg", options={'HIDDEN'})

    padding: FloatProperty(name="Padding %", default=3.0, min=0.0, max=50.0,
                           soft_max=20.0, subtype='PERCENTAGE')
    units_per_blender: FloatProperty(name="SVG units / BU", default=100.0,
                                     min=1.0, max=10000.0)
    z_tolerance: FloatProperty(name="Z tolerance",
                               default=COPLANAR_TOL_DEFAULT,
                               min=0.0, max=1.0, precision=5)
    apply_modifiers: BoolProperty(name="Apply modifiers", default=True)

    @classmethod
    def poll(cls, context):
        return any(o.type in EXPORTABLE_TYPES for o in context.selected_objects)

    def execute(self, context):
        sel = [o for o in context.selected_objects if o.type in EXPORTABLE_TYPES]
        depsgraph = context.evaluated_depsgraph_get()
        ok, msg = check_batch_coplanar(sel, depsgraph, self.apply_modifiers,
                                       self.z_tolerance)
        if not ok:
            self.report({'ERROR'}, msg)
            return {'CANCELLED'}
        items, xs, ys = collect_object_paths(sel, depsgraph, self.apply_modifiers, None)
        if not items:
            self.report({'ERROR'}, "No boundary geometry found in selection.")
            return {'CANCELLED'}
        try:
            write_svg(self.filepath, items, xs, ys, self.padding, self.units_per_blender)
        except Exception as e:
            self.report({'ERROR'}, f"Export failed: {e}")
            return {'CANCELLED'}
        self.report({'INFO'}, f"SVGo! → {len(items)} object(s) → {self.filepath}")
        return {'FINISHED'}


class SVGO_OT_palette_add(Operator):
    """Save the current Fill Color to the palette."""
    bl_idname = "svgo.palette_add"
    bl_label = "Save current color to palette"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        p = context.scene.svgo
        e = p.palette.add()
        # Auto-name "Color N" so it's clearly editable
        n = len(p.palette)
        e.name = f"Color{n:02d}"
        e.color = p.fill_color
        p.palette_index = n - 1
        return {'FINISHED'}


class SVGO_OT_palette_remove(Operator):
    """Remove a palette entry by index."""
    bl_idname = "svgo.palette_remove"
    bl_label = "Remove palette color"
    bl_options = {'REGISTER', 'UNDO'}

    index: IntProperty(default=-1)

    def execute(self, context):
        p = context.scene.svgo
        idx = self.index if self.index >= 0 else p.palette_index
        if not (0 <= idx < len(p.palette)):
            return {'CANCELLED'}
        p.palette.remove(idx)
        p.palette_index = max(0, min(p.palette_index, len(p.palette) - 1))
        return {'FINISHED'}


def _strip_palette_suffix(name, palette_names):
    """If `name` ends with -<X> where X is a palette entry name, strip it."""
    if "-" not in name:
        return name
    stem, _, tail = name.rpartition("-")
    if stem and tail in palette_names:
        return stem
    return name


class SVGO_OT_palette_apply(Operator):
    """Apply a palette color to fill + suffix the active object's name."""
    bl_idname = "svgo.palette_apply"
    bl_label = "Apply palette color"
    bl_options = {'REGISTER', 'UNDO'}

    index: IntProperty(default=-1)

    def execute(self, context):
        p = context.scene.svgo
        idx = self.index if self.index >= 0 else p.palette_index
        if not (0 <= idx < len(p.palette)):
            self.report({'ERROR'}, "No palette entry selected.")
            return {'CANCELLED'}
        entry = p.palette[idx]

        # Set the override fill (and turn override on so the color is actually used)
        p.fill_color = entry.color
        p.override_fill = True
        p.palette_index = idx

        # Rename the active object: strip any existing palette suffix, append new one.
        obj = context.active_object
        if obj is None:
            self.report({'WARNING'},
                        f"Applied {entry.name} — no active object to rename.")
            return {'FINISHED'}
        suffix = entry.name.strip()
        if not suffix:
            self.report({'INFO'}, "Applied color (palette entry has no name to suffix).")
            return {'FINISHED'}
        palette_names = {e.name for e in p.palette if e.name.strip()}
        base = _strip_palette_suffix(obj.name, palette_names)
        new_name = f"{base}-{suffix}" if base else suffix
        if obj.name != new_name:
            obj.name = new_name
        self.report({'INFO'}, f"{entry.name} → {obj.name}")
        return {'FINISHED'}


class SVGO_OT_flatten_z(Operator):
    """Snap all selected objects' vertices to z = 0 (in object space)."""
    bl_idname = "svgo.flatten_z"
    bl_label = "Flatten Selection to Z=0"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return any(o.type == 'MESH' for o in context.selected_objects)

    def execute(self, context):
        n = 0
        for obj in context.selected_objects:
            if obj.type != 'MESH':
                continue
            mw = obj.matrix_world
            inv = mw.inverted()
            for v in obj.data.vertices:
                w = mw @ v.co
                w.z = 0.0
                v.co = inv @ w
            obj.data.update()
            n += 1
        self.report({'INFO'}, f"Flattened {n} mesh(es) to world z=0.")
        return {'FINISHED'}


# ── UI ───────────────────────────────────────────────────────────────────────

class SVGO_PT_panel(Panel):
    bl_label = "SVGo!"
    bl_idname = "SVGO_PT_panel"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "SVGo!"

    def draw(self, context):
        layout = self.layout
        p = context.scene.svgo
        active_col = get_active_collection(context) if p.use_active_collection else None
        source_objs, src_err = get_export_objects(context, p.use_active_collection)

        # — source / coplanar status —
        box = layout.box()
        if p.use_active_collection:
            if active_col:
                box.label(text=f"Collection: {active_col.name}", icon='OUTLINER_COLLECTION')
                box.label(text=f"Objects: {len(source_objs)}", icon='OUTLINER_OB_MESH')
            else:
                box.label(text="No active collection", icon='ERROR')
                box.label(text="Pick a collection in the Outliner")
        else:
            box.label(text=f"Selected: {len(source_objs)}", icon='OUTLINER_OB_MESH')

        if source_objs and not src_err:
            depsgraph = context.evaluated_depsgraph_get()
            ok, msg = check_batch_coplanar(source_objs, depsgraph,
                                           p.apply_modifiers, p.z_tolerance)
            if ok:
                box.label(text="Coplanar ✓", icon='CHECKMARK')
            else:
                box.label(text="Not coplanar", icon='ERROR')
                short = (msg[:55] + '…') if len(msg) > 55 else msg
                box.label(text=short)
                box.operator("svgo.flatten_z", icon='IPO_LINEAR')

        # — source mode —
        col = layout.column(align=True)
        col.label(text="Source", icon='RESTRICT_SELECT_OFF')
        col.prop(p, "use_active_collection")

        # — output —
        col = layout.column(align=True)
        col.label(text="Output", icon='FILE_FOLDER')
        col.prop(p, "output_folder", text="")
        col.prop(p, "folder_work")

        # — appearance —
        col = layout.column(align=True)
        col.label(text="Appearance", icon='MATERIAL')
        col.prop(p, "override_fill")
        row = col.row(align=True)
        row.enabled = p.override_fill
        row.prop(p, "fill_color", text="")
        row.operator("svgo.palette_add", text="", icon='ADD')

        # — palette: each entry is one row with [color | name | apply | x] —
        if len(p.palette):
            pal = col.column(align=True)
            pal.enabled = p.override_fill
            pal.label(text="Palette  (click apply → suffixes active object)",
                      icon='COLOR')
            for i, entry in enumerate(p.palette):
                r = pal.row(align=True)
                r.prop(entry, "color", text="")
                r.prop(entry, "name", text="")
                op = r.operator("svgo.palette_apply", text="", icon='CHECKMARK')
                op.index = i
                rm = r.operator("svgo.palette_remove", text="", icon='X')
                rm.index = i

        # — geometry / numerics —
        col = layout.column(align=True)
        col.label(text="Geometry", icon='MESH_DATA')
        col.prop(p, "apply_modifiers")
        col.prop(p, "padding")
        col.prop(p, "units_per_blender")
        col.prop(p, "z_tolerance")

        # — finish —
        layout.separator()
        layout.prop(p, "open_after_export")
        layout.operator("svgo.export_panel", icon='EXPORT')


def menu_export(self, context):
    self.layout.operator(SVGO_OT_export_dialog.bl_idname, text="SVGo! (.svg)")


classes = (
    SVGOPaletteEntry,
    SVGOProperties,
    SVGO_OT_export_panel,
    SVGO_OT_export_dialog,
    SVGO_OT_flatten_z,
    SVGO_OT_palette_add,
    SVGO_OT_palette_remove,
    SVGO_OT_palette_apply,
    SVGO_PT_panel,
)


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.Scene.svgo = PointerProperty(type=SVGOProperties)
    bpy.types.TOPBAR_MT_file_export.append(menu_export)


def unregister():
    bpy.types.TOPBAR_MT_file_export.remove(menu_export)
    del bpy.types.Scene.svgo
    for c in reversed(classes):
        bpy.utils.unregister_class(c)


if __name__ == "__main__":
    register()
