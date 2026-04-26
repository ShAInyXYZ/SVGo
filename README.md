<p align="center">
  <img alt="SVGo!" src="assets/svgo-logo.svg" width="480">
</p>

# SVGo!

> **Blender → clean vector SVG.** Select objects, click Export, get real geometry — not raster traces.

A small Blender addon for designers and brand-identity work. Treats Blender as a 2D vector source: lay out shapes flat on a single Z plane, hit Export, and SVGo! writes a real SVG with hand-crafted `<path>` data, evenodd fill (so cut-outs work), tight padded bounding boxes, and per-object grouping.

Designed for the workflow where you'd otherwise reach for Adobe Illustrator — but you already model everything in Blender.

---

## Why

Blender's built-in vector tools (Grease Pencil → SVG, Freestyle SVG exporter) are heavy and aimed at lineart, not flat design. **SVGo!** is the opposite: it ignores all the rendering pipeline, walks the mesh boundary edges directly, and emits clean compact SVGs.

| You get                                                               | You don't get                                       |
|-----------------------------------------------------------------------|-----------------------------------------------------|
| Real `<path>` geometry from your mesh                                 | Raster bitmaps wrapped in `<image>` tags            |
| Boolean cut-outs honored (via `fill-rule="evenodd"`)                  | An online subscription                              |
| Curve and Text objects auto-converted on export                       | Lineart / Freestyle / NPR shading                  |
| Tight bounding box, configurable padding                              | A "designed by AI" pop-up                           |
| Per-object grouping with `<g id="…">`                                  | A 200 MB install                                    |

Output is plain text, scales infinitely, drops straight into Figma / Sketch / Affinity / Inkscape / the web.

---

## Install

1. Download or clone this repo
2. Blender ▸ *Edit ▸ Preferences ▸ Add-ons ▸ Install…*
3. Pick `svgo/__init__.py` (or zip the `svgo/` folder and pick the zip)
4. Tick **SVGo!** in the add-on list

The panel appears in the 3D Viewport sidebar (`N`) under the **SVGo!** tab. There's also a *File ▸ Export ▸ SVGo!* one-shot dialog.

### Dev install (live editing)

Hardlink the source into Blender's addon folder so edits in the repo go live without re-install:

```bash
ln "$(pwd)/svgo/__init__.py" \
   ~/.config/blender/<version>/scripts/addons/svgo/__init__.py
```

(Create the target `svgo/` directory first.)

Tested against Blender **3.0 → 5.0**.

---

## Quick start

1. Lay out your shapes flat on the XY plane (everything at the same Z).
2. Select the objects you want to export.
3. Open the *SVGo!* sidebar.
4. Pick an output folder.
5. Hit **Export**.

That's it. The output filename comes from the active object — or its collection, if it has one — so consecutive exports don't overwrite each other.

---

## Features

### Source — what gets exported

| Mode                       | Behavior                                                                                                |
|----------------------------|---------------------------------------------------------------------------------------------------------|
| **Selection** *(default)*  | Exports the viewport selection.                                                                          |
| **Use Active Collection**  | Ignores selection. Pulls every object from the outliner's active collection (recursive via `all_objects`). One click. |

### Output

| Mode                      | Behavior                                                                                                                            |
|---------------------------|-------------------------------------------------------------------------------------------------------------------------------------|
| **Combined** *(default)*  | Selection → one SVG, named after the **active object**. |
| **FolderWork**            | Each object's parent collection becomes a subfolder; each object becomes its own SVG inside. |

**Every export lands inside a per-object subfolder.** The folder is named after the *base* object name — i.e. with any palette-color suffix stripped. So all color variants of the same shape stack neatly in one folder, instead of scattering at the root.

```
# Combined mode:
output/
└── Chevron/                       ← base name (suffix stripped)
    ├── Chevron-Teal.svg            ← full names with palette suffix
    ├── Chevron-Coral.svg
    └── Chevron-Charcoal.svg

# FolderWork mode:
output/
├── Logo_Primary/                  ← collection name
│   ├── Chevron/
│   │   ├── Chevron-Teal.svg
│   │   └── Chevron-Coral.svg
│   └── Wordmark/
│       ├── Wordmark-Teal.svg
│       └── Wordmark-Coral.svg
└── Logo_Mark/
    └── Chevron/
        └── Chevron-Teal.svg
```

If an object name has no palette suffix at all, the structure is just `output/MyObject/MyObject.svg` — still in its own folder, ready for variants you might add later.

### Color — palette + smart suffix

- **Override Fill** toggle: ignore per-material colors, use one chosen color for everything.
- **Palette**: save reusable colors in the panel. Each entry is a row with a color swatch, an editable name (e.g. "Teal", "Coral"), an Apply button, and a Remove button.
- **One-click apply**:
  - Sets the fill color
  - Turns Override Fill on
  - Renames the active object with a `-<color>` suffix (`Chevron` → `Chevron-Teal`)
- **Smart suffix replacement**: if the active object already ends in a known palette suffix (`Chevron-Teal`), clicking a different color **replaces** the suffix instead of stacking it (`Chevron-Teal` + Coral → `Chevron-Coral`, not `Chevron-Teal-Coral`).
- Palette is persisted in the `.blend` file. *(Per-blend, not global — for now.)*

### Geometry

- **Apply modifiers** (default ON) — uses the depsgraph so Boolean cut-outs, Mirror, Subdiv, Solidify etc. are honored. Without it, mesh holes wouldn't show in the SVG.
- **Curve / Text / Surface support** — auto-converted to mesh on export via `to_mesh()`. You can author the wordmark with real Bezier curves or Blender Text and get clean SVG output.
- **Coplanarity check** — the addon enforces all selected vertices share the same world-Z (within tolerance). If not, it tells you which objects to flatten and offers a one-click **Flatten to Z=0** button.
- **Bounding box** — computed across the export batch (so multiple objects share one consistent canvas), with configurable percentage padding (default 3%).
- **Boundary loops** — walks edges with one face only, traces them into closed loops, emits each loop as a subpath of a single `<path>` per object. With `fill-rule="evenodd"`, cut-outs (separate inner loops) render correctly.

### UX

- **Open after export** — opens the SVG (or output folder, if multiple files) when done.
- **Live status** in the panel: selection / collection name, object count, coplanarity check.
- **Two operators** — `svgo.export_panel` (uses panel state) and `svgo.export_dialog` (file dialog, available from File ▸ Export ▸ SVGo!).

---

## Output format

Every SVG is:

- Plain XML, hand-written (no Blender export bloat)
- One `<g id="<object name>">` per object
- One `<path d="…" fill="<color>" fill-rule="evenodd"/>` per group
- Coordinates in pixels — `units_per_blender` setting (default `100`) controls Blender unit → pixel scale
- Coordinate origin top-left (Blender Y axis flipped to match SVG convention)

Sample output (truncated):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg"
     width="673.832" height="663.609"
     viewBox="0 0 673.832 663.609">
  <!-- Generated by SVGo! (Blender addon) -->
  <g id="Chevron">
    <path d="M196.147 24.228 L988.299 24.228 L998.317 34.752 …Z
             M196.147 462.538 L196.147 815.733 L483.714 815.733 …Z"
          fill="#40a5a2" fill-rule="evenodd"/>
  </g>
</svg>
```

---

## Constraints / known limits

- **Single Z plane only** — vertices must share Z (within tolerance). The addon checks and refuses otherwise. *(Why: the export is 2D, depth doesn't translate.)*
- **No strokes / no gradients yet** — fill only. Single solid color per `<path>`.
- **Curves with bevel/extrude** — get tessellated into 3D meshes that fail the coplanarity check. Flatten or remove bevel/extrude first.
- **No animation** — single-frame export.

---

## Contributing

Issues, ideas, and pull requests welcome. The whole addon is one Python file (`svgo/__init__.py`, ~700 lines) and aims to stay that way — add a feature, don't add a framework.

Things I'd genuinely like help with:
- Stroke/outline mode (export as stroked paths instead of filled)
- Gradient fill support (probably from material color ramps)
- Per-object asymmetric padding
- Global palette (move from Scene properties to AddonPreferences for cross-`.blend` reuse)
- Native ZIP install (so Blender's "Install from File" works on the repo zip directly)

---

## License

MIT — see [LICENSE](LICENSE).

Use it, modify it, ship it commercially. Just keep the copyright notice in derivatives.

---

## Author

**Mounir Belahbib** ([ShAInyXYZ](https://github.com/ShAInyXYZ)) · Shiny Studio OÜ.

Originally built as an internal tool for the Keishadai brand identity work — flat geometric shapes, lots of color variants, hate Adobe's pricing. Spun out as a standalone addon because it ended up doing the job better than the commercial alternatives, and the workflow generalizes well beyond brand kits.
