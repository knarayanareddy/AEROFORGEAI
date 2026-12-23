# CAD parity matrix — AeroForge CAD Studio vs OpenCADStudio

**Status date:** 2026-12-23
**Focus:** CAD only (2D drafting, 3D modeling, formats, automation). CAM
and FEA panels are tracked in [`docs/cad-vertical-status.md`](cad-vertical-status.md).
**Upstream audit target:** OpenCADStudio
https://github.com/HakanSeven12/OpenCADStudio at commit
`c7165823ef078bdf88359cefcdc5b3467cd27bee` (HEAD on 2026-12-23; `Cargo.toml`
version `2026.52.0`, license `GPL-3.0-or-later`).
**Companion docs:** [`docs/cad-editor-parity-plan.md`](cad-editor-parity-plan.md)
(architecture and phases), [`docs/cad-kernel-options.md`](cad-kernel-options.md)
(kernel evaluation), [`docs/opencadstudio-adopted-assets.md`](opencadstudio-adopted-assets.md)
(vendored reference assets).

## Short answer

AeroForge CAD Studio is a small, offline browser 2D sketch workspace. It is not
yet close to OpenCADStudio feature parity. OpenCADStudio is a 24-workspace-member
Rust application (24 members in `Cargo.toml`, including the `android` shell and
23 crates under `crates/`) with native DWG/DXF, a B-rep solid kernel, 701
documented commands, layouts and plot styles, and native plugins.

**Post-write update:** the sibling work marked "in progress" below (object snaps,
ellipse and spline entities, CAD command-line panel, and shaded 3D mesh viewer)
landed in this change set after this matrix was drafted. Later in the same
change set AeroForge also added single-level block definitions/inserts/explode
(`src/lib/cadSketch.ts`), a browser paper-space layout and SVG/PDF plot panel
(`src/lib/cadLayout.ts`, `CADLayoutPanel.tsx`), and an embedded real
OpenCADStudio v2026.52 web workspace served same-origin at `/app/?embed=1` with
real sketch DXF and verified DXF/DWG artifact handoff (`OpenCADStudioWorkspace.tsx`,
`src/lib/ocsHandoff.ts`, `docs/opencadstudio-web-embed.md`). The web workspace
gives AeroForge access to OpenCADStudio's web-build DWG/DXF, 3D solid, STEP,
hatch, layout, and command features; native desktop plugins and the REST/MCP
sidecar still require a separately staged desktop binary. Explicit GPL-3.0-or-later
notices and source links are in `THIRD-PARTY-NOTICES.md` and the workspace UI.
The unverified backend bridge panel and `/v1/cad/editor/*` routes are kept out
of the running app (`production_app.py` does not mount them; `production_api.py`
registers editor routes only when a test caller explicitly passes a bridge).
Treat those rows as shipped in `main`'s working tree; check
`docs/cad-vertical-status.md` for the verification record and remaining limits.

The truthful position after this change set:

- **Working today in AeroForge:** line, polyline, rectangle, circle, arc, text,
  and dimension entities; layers; grid snap; pan/zoom; select and drag;
  undo/redo; JSON/DXF/SVG export; JSON/DXF import; deterministic typed prompt
  and JSON host API; two constrained CadQuery server templates (`wedge-2d`,
  `mounting-bracket-3d`) with STEP/DXF/STL export, QA, and Gmsh meshing; an
  optional isolated OpenCADStudio sidecar bridge code with fake-REST tests
  (not mounted in the running app until a real OpenCADStudio binary test), part
  preview, CAM/FEA panels.
- **In progress in this change set (worker agents, not counted as shipped):**
  object snaps, ellipse and spline entities, a CAD command-line/script panel,
  and a shaded 3D mesh viewer. These count only after their tests and the
  production build pass.
- **Not present:** B-rep 3D editing in the browser, feature tree, DWG/DXF
  read/write, layouts/paper space/viewports/plot styles, hatches, blocks,
  external references, splines/ellipses in the released sketch schema, full
  object-snap set, dimension/leader/table depth, LISP/Python/native plugins.
- **Parity claim:** none. The matrix below is the acceptance list. A row passes
  only when its own tests and staging evidence exist.

## Upstream audit facts (sourced)

- **Command surface:** `docs/commands-reference.md` (copied to
  [`third_party/opencadstudio/docs/commands-reference.md`](../third_party/opencadstudio/docs/commands-reference.md))
  states it was generated from the OpenCADStudio command registry at commit
  `f664c42` (2026-11-02): **701 registered commands** (typed names, `-`
  command-line forms, and internal sub-command tokens), **203 system
  variables**, **247 default `ocad.pgp` aliases**. Category counts sum to 701:
  3D Modeling 36, Annotation 57, Block Editor & Blocks 30, Blocks & References
  37, Dimension 19, Draw 79, Import/export & references 47, Inquiry & Measure
  6, Layers & Properties 33, Layout 1, Modify 64, Parametric 58, Plot & print
  15, Point clouds 14, Sheet sets 7, SpaceMouse 6, System & Utilities 65,
  View & Navigation 47, Other 80.
- **2D entity model:** `crates/ocs_model/src/entities/` contains 88 Rust files
  for entity records, including `line.rs`, `lwpolyline.rs`, `polyline.rs`,
  `circle.rs`, `arc.rs`, `ellipse.rs`, `spline.rs`, `hatch.rs`, `mtext.rs`,
  `text.rs`, `dimension/`, `leader.rs`, `multileader.rs`, `tolerance.rs`,
  `table/`, `block_ref.rs`, `insert.rs`, `xref_info.rs`, `underlay.rs`,
  `raster_image.rs`, `point.rs`, `mesh.rs`, `solid.rs`, `solid3d.rs`,
  `surface`/`profile` helpers, `helix.rs`, `revcloud.rs`, `shape.rs`,
  `viewport.rs`, `layout_sheet.rs`, and `acis_import.rs`/`acis_export.rs`.
  The `EntityType` enum itself is imported from the external
  `opencaddocument` crate (`crates/ocs_model/Cargo.toml`, git rev
  `fda16b964354c4dd3e06e1f313ada22efc2762e0`).
- **Object snaps:** `crates/ocs_render/src/snap.rs` defines 20 `SnapType`
  variants. `ALL_SNAP_MODES` lists 14 2D object-snap modes: Endpoint, Midpoint,
  Center, Geometric Center, Node, Quadrant, Intersection, Extension, Insertion,
  Perpendicular, Tangent, Nearest, Apparent Intersection, Parallel. Six 3D
  modes are separate (Vertex, Edge Midpoint, Face Center, Knot, Face
  Perpendicular, Nearest Face). Grid snap is a separate toggle, not an object
  snap mode.
- **3D solids and kernel:** `crates/ocs_solid/src/model.rs` exposes B-rep
  operations `make_box`, `make_cylinder`, `make_sphere`, `make_cone`,
  `make_torus`, `extrude`, `loft`, `loft_to_point`, `boolean`, `transform`,
  plus sweep/surfacing/history/ACIS modules. The kernel is the external
  `solidcore` git crate (`crates/ocs_solid/Cargo.toml`, git rev
  `8d13606427d8f54d4acb41d01ad6aee88579283a`), not code inside the OpenCADStudio
  tree. STEP import/exact export lives in `crates/step-export` (README lists
  STEP AP203/AP214/AP242).
- **Formats (README "File workflows"):** DWG read/write with versioned save
  targets R14 through 2018; DXF read/write R14 through 2018; IFC 2D floor plans
  (`IFC2PLAN`) and `.ifccad`; BAK/SV$ backups; OBJ import; SVG/SVGZ import;
  LandXML `CgPoint` import; STL export; STEP AP203/214/242 import and exact
  B-rep export; PDF plot on desktop; CSV property extraction; CTB/STB plot
  styles. Version strings in `crates/ocs_io/src/io/mod.rs` list DWG/DXF 2018,
  2013, 2010, 2007, 2004, 2000, R14. No IGES support is listed.
- **Rendering and UI:** README lists GPU 2D/3D viewports through `wgpu` with
  orthographic and perspective cameras; `crates/ocs_render` is the largest
  crate by source size in this sparse checkout (about 12 MB), with `snap.rs`,
  `scene/`, shaders under `src/shaders/`.
- **Automation and plugins:** 701 commands, script files (`SCRIPT`), headless
  `--serve`, loopback REST `--http`, MCP `--mcp`, web control API, and native
  out-of-process plugins (`crates/ocs_plugin_api`, `plugins/opencad-lisp-and-ide`,
  `plugins/opencad-python`). See `third_party/opencadstudio/docs/automation/`
  and `docs/plugin-architecture.md`.
- **Not verified:** the upstream audit is a source-file and docs inspection
  only. No Rust build, OpenCADStudio binary, web/WASM bundle, or plugin was
  executed in this sandbox (no Rust toolchain, no desktop display, no pinned
  release installed). Category and command counts come from the upstream
  generated reference at `f664c42`, not from running the current build.

## Parity matrix

AeroForge column = code in this repository on 2026-12-23, including the
uncommitted change set unless marked "in progress". OpenCADStudio column = audit
above. Priority is for the CAD-first path toward CAM/FEA-grade geometry.

| Capability | AeroForge now | OpenCADStudio | Gap / priority | Target slice |
| --- | --- | --- | --- | --- |
| 2D line, polyline, rectangle, circle, arc | Yes, in browser (`src/lib/cadSketch.ts`) | Yes, plus 2P/3P/TTR circles, 11 arc methods, 3D polyline, construction geometry | Low; base drafting exists | Keep; add arc/circle construction methods |
| 2D ellipse, spline, helix, revcloud, mline, point, ray, xline | No | `ellipse.rs`, `spline.rs`, `helix.rs`, `revcloud.rs`, `mline.rs`, `point.rs`, `ray.rs` etc. | **High** for mechanical CAD (CAM/FEA profiles) | Object snaps + ellipse/spline (in progress); then helix/mline only if needed |
| Text, mtext, field, shape | Basic text only | `text.rs`, `mtext.rs`, `field.rs`, `shape.rs`, inline formatting editor | Medium | Text styles, multiline text, alignment |
| Dimensions, leaders, tolerances, tables | One linear-aligned dimension entity | Full dimension types, overrides, associative dimensions, leaders, multileaders, tolerances, tables (`dimension/`, `leader*.rs`, `tolerance.rs`, `table/`) | Medium-high; needed for production drawings | Dimension styles and associative dimensions first |
| Hatches and fills | No | `hatch.rs`, hatch editor module, boundary detection | Medium | Hatch entity, pattern picker, boundary from closed profile |
| Object snaps and tracking | Grid snap only; object snaps in progress this change set | 14 2D modes + 6 3D modes, tracking (`OTRACK`), overrides (`crates/ocs_render/src/snap.rs`) | **High** for usable drafting | Snaps (in progress), then perpendicular/tangent/extension/tracking |
| Editing ops | Move (selected/ids via ops), delete, undo/redo; interactive drag move | Move, copy, rotate, scale, mirror, offset, trim, extend, fillet, chamfer, array, explode, join, break, stretch, align, 3D transforms | **High**; only move/delete exist | Trim/extend/offset/fillet/chamfer/copy/rotate/scale/mirror ops with tests |
| Layers and properties | Add layer via op, visibility, lock, per-entity color | Layers palette, linetypes, lineweights, by-layer/by-block properties, match properties, layer states | Medium | Layer manager UI + linetypes/lineweights + property editing |
| Blocks and attributes | No | `block_ref.rs`, `insert.rs`, `attribute.rs`, block editor (30 commands), block authoring (37 commands) | Medium-high | Block definition/insert/explode in sketch schema |
| External references and underlays | No | Xrefs (`xref_info.rs`, XREF/XATTACH), PDF/DWF/DGN/image underlays, clipping, point clouds | Low-medium for CAD core; high for civil | Keep via OpenCADStudio sidecar first |
| Layouts, paper space, viewports, plotting | No | Model/paper space, layouts, viewports, plot styles CTB/STB, PDF/DWF/plot commands (Layout 1, Plot & print 15 commands) | Medium but large; defer | Layout/plot later, or sidecar |
| File formats — JSON/SVG/DXF | JSON/SVG/DXF export, JSON/DXF import (basic ASCII DXF subset) | DWG/DXF R14-2018 read/write, SVG/SVGZ import, PDF plot, CSV extraction | **High**; DXF write is basic, DWG absent | Richer DXF (ellipse/spline/hatch/blocks), then DWG via sidecar |
| File formats — STEP/STL/OBJ | STEP/DXF/STL export from two fixed CadQuery templates; no STEP import in browser | STEP AP203/214/242 import + exact B-rep export; STL export; OBJ import; ACIS `.sat` import | **Highest** for CAM/FEA; only fixed templates exist | Typed server feature tree, STEP import QA, generic STEP/STL from edited parts |
| 3D solid primitives | Two fixed templates (wedge-2d is 2D; bracket-3d is 3D plate with holes) | Box, cylinder, sphere, cone, torus, pyramid, wedge, polysolid | **Highest**; no general primitives in AeroForge | Server CadQuery feature tree: box/cylinder/extrude/boolean/fillet/hole |
| 3D modeling ops | None in browser; server templates only | Extrude, revolve, sweep, loft, booleans (union/subtract/intersect), fillet/chamfer edges, shell, press-pull, slice, section, thicken, interference, ACIS tessellation | **Highest**; far from parity | Feature-tree ops with STEP re-import QA and watertight gates |
| 3D editing and feature history | None | Parametric command family (58 commands), history/rebuild (`ocs_solid/src/history.rs`) | **Highest** | Editable feature tree in browser backed by server engine |
| 3D viewport and rendering | SVG wireframe STL preview; shaded solid viewer in progress this change set | GPU `wgpu` 2D/3D viewports, orthographic/perspective cameras, visual styles, section planes | High | Shaded viewer (in progress); then multi-view, edges, sections |
| Precise 2D measurement | Bounds/measure helpers, selected entity readout | DIST, MEASUREGEOM distance/radius/angle/area, quick measure, associative dimension radius | Medium | Measure tools and area/perimeter panel |
| Command line, aliases, scripts | Typed JSON host API + short deterministic prompt; command-line panel in progress | 701 commands, 247 aliases, 203 sysvars, `SCRIPT` batch files, transparent commands | High | Command-line/script panel (in progress); alias table; script file load |
| Automation API and MCP | Browser host API (`window.aeroforgeCadStudio`), same-origin job API, optional editor bridge (fake-server tested) | `--serve` JSONL, loopback REST with OpenAPI, MCP stdio/HTTP, web control API, 701 commands | Medium | Keep host API; map command catalog to bridge ops; add MCP only with real engine |
| Native plugins and scripting | No plugin system | Out-of-process `cdylib` plugins (`ocs_plugin_api`), plugin marketplace, LISP/Python plugin crates | Low for CAD-first core | Separate optional repo or sidecar; do not bundle |
| Units, constraints, expressions | Millimetres only; no constraints | `ocs_constraints`, `ocs_expr`, units headers, parametrics (58 commands) | Medium-high for parametric CAD | Constraint/expression schema on the server feature tree |
| Performance / offline | Offline browser, single canvas, small bundle (~630 kB) | Native GPU app and large WASM web build (~223 MB WASM in v2026.52 research) | AeroForge wins offline/size; OCS wins large-drawing performance | Keep offline CAD Studio; server/browser kernel for heavy models |

## Priority order for CAD-first parity (CAM/FEA driven)

1. **Robust B-rep solids and STEP.** CAM and FEA need watertight exact solids,
   not meshes. This is the largest gap and the one that unlocks downstream
   workflows. Build a typed feature tree on the existing CadQuery/OCP server
   (`box`, `cylinder`, sketch→extrude, boolean, fillet/chamfer, hole) with STEP
   re-import QA, watertight checks, deterministic tessellation, and manifest
   artifacts. Use the OpenCADStudio sidecar now for interactive edits that need
   full 3D parity.
2. **2D drafting depth.** Object snaps, ellipse/spline, trim/extend/offset,
   fillet/chamfer, hatches, blocks. Needed for real profiles and drawings; the
   current change set starts snaps and ellipse/spline.
3. **Exchange formats.** Richer DXF (ellipse/spline/hatch/block), DWG read/write
   (via OpenCADStudio sidecar until a kernel path exists), STEP AP203/214/242
   import/export, STL/OBJ import. Validate round-trip hashes and units.
4. **Editor shell.** Feature tree, properties/layers, measurements, command line
   and scripts, shaded/perspective viewport. Layouts/paper space/plot styles come
   after model-space CAD is solid.
5. **Automation breadth and plugins.** Map the copied command catalog and
   aliases to supported ops, add script files, align REST/MCP surface with the
   copied OpenAPI spec, and only then consider native plugin parity.

## Build vs adopt, in one paragraph

The kernel evaluation in [`docs/cad-kernel-options.md`](cad-kernel-options.md)
recommends: keep the Python CadQuery/OCP + Gmsh service as the geometry engine
of record and extend it to a typed feature tree; use OpenCADStudio as a separate
GPL-3.0 desktop sidecar through the existing `/v1/cad/editor` bridge for full
editing parity now (no upstream binary is bundled or verified here); consider a
browser OCCT WASM worker only after a licence, bundle-size, CSP, and STEP
round-trip spike; and do not write a B-rep kernel from scratch. OpenCADStudio's
3D kernel is the external Solidcore crate, so "taking its kernel" is a
dependency and licence decision, not a copy-paste of in-tree source.

## Next five slices with acceptance criteria

1. **2D snap + curve entities (this change set, in progress).** Deliver object
   snaps (at minimum Endpoint, Midpoint, Center, Quadrant, Intersection,
   Nearest), ellipse, and spline across document schema, canvas tools, hit
   testing, move/delete, SVG/DXF/JSON export, Geometry rendering, and typed
   agent ops. Gate: unit tests for each entity and snap mode, DXF/SVG round-trip
   tests, production build passes, no regression to existing test ids.
2. **Server 3D feature tree v1.** Typed `aeroforge.cad-model.v1` document with
   box, cylinder, extrude-from-profile, boolean union/subtract, fillet, and
   through-hole; server validation; CadQuery builder; STEP re-import QA;
   watertight check; STL/tessellation artifact; Gmsh mesh gate; API + worker
   tests. Gate: a bracket-like part built from features passes QA and mesh
   gates with stable hashes; invalid features fail closed.
3. **STEP/DXF exchange hardening.** STEP import (validated units/tolerance) into
   the feature tree or QA-only inspection; DXF export of ellipse/spline/hatch/
   blocks; DWG via sidecar with open/edit/export SHA-256 round-trip recorded.
   Gate: round-trip fixtures, hash checks, no silent precision claims.
4. **Editor shell v1.** Feature tree panel with add/edit/delete/rebuild, layer
   and property editor, measurement tools (distance/radius/angle/area), command
   line/script panel wired into production, shaded 3D viewport with perspective
   toggle. Gate: unit tests, mocked-API panel tests, production Playwright
   smoke, no CSP errors.
5. **Automation alignment.** Map copied 701-command reference categories to
   supported AeroForge ops and aliases; script file execution in browser; align
   `/v1/cad/editor` bridge calls and error codes with the copied OpenAPI spec,
   including `open`/`new` staging validation against a pinned OpenCADStudio
   binary. Gate: staging checklist with real binary, audit events, and
   fail-closed behavior without configuration.

## Not delivered / not verified

- No OpenCADStudio desktop binary, Rust build, or plugin was run. The fetched
  v2026.52 web/WASM build was run in a browser: the embedded workspace loaded,
  accepted sketch and artifact DXF handoffs, and drew and edited a line through
  its live control API. Its feature counts come from source/docs inspection at
  commit `c716582`.
- No full B-rep 3D editing, feature tree, STEP import, DWG/DXF write parity,
  layouts/plot, hatches, blocks, xrefs, or native plugins in AeroForge.
- Sibling work in this change set (snaps, ellipse/spline, command line, shaded
  viewer) was in progress when this matrix was written; treat those rows as
  planned until their tests land.
- The isolated editor bridge routes were tested against a fake REST server
  only; `open` and `new` passthrough calls still need staging validation. The
  bridge is not mounted in `production_app.py`, its routes are absent unless a
  test caller explicitly passes a bridge, and `CADEditorPanel` is not mounted
  in either app view.
- No licence review was performed. Explicit notices are in
  `THIRD-PARTY-NOTICES.md`, `third_party/opencadstudio/NOTICE.md`, and the
  OpenCADStudio workspace UI; the AeroForge repository root still has no
  project-level LICENSE file.

## Sources

- AeroForge repository: `src/lib/cadSketch.ts`, `src/components/cad/CADStudioPanel.tsx`,
  `src/lib/cadStudioAgent.ts`, `integration/aeroforge_integration/cad_*.py`,
  `docs/cad-vertical-status.md`, `docs/cad-editor-parity-plan.md`,
  `docs/cad-kernel-options.md`.
- OpenCADStudio upstream at `c7165823ef078bdf88359cefcdc5b3467cd27bee`:
  `README.md`, `Cargo.toml`, `crates/ocs_commands/src/modules/registry.rs`,
  `crates/ocs_render/src/snap.rs`, `crates/ocs_model/src/entities/`,
  `crates/ocs_solid/src/model.rs`, `crates/ocs_io/src/io/mod.rs`,
  `crates/step-export/`, `docs/commands-reference.md`.
- Vendored copies in this repo:
  [`third_party/opencadstudio/docs/commands-reference.md`](../third_party/opencadstudio/docs/commands-reference.md),
  [`third_party/opencadstudio/src/rest_openapi.json`](../third_party/opencadstudio/src/rest_openapi.json),
  [`third_party/opencadstudio/NOTICE.md`](../third_party/opencadstudio/NOTICE.md).
- Upstream URL: https://github.com/HakanSeven12/OpenCADStudio
