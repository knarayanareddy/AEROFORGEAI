# Agent-controlled CAD workspace research — 2026-12-22

## Question

How can AeroForge get a detailed CAD workspace that works in the browser and can
be controlled by an agent or LLM, with OpenCADStudio
(https://github.com/HakanSeven12/OpenCADStudio) as the reference? Can we adapt
OpenCADStudio, parts of it, or use Rust?

## Findings: OpenCADStudio

- **Stack:** Rust workspace of about 24 crates with an `iced` UI and `wgpu`
  rendering (Vulkan/DX12/Metal natively, WebGL2 on wasm). Geometry uses an
  in-tree Rust kernel (`opencadkernel` / `solidcore`) plus the
  `opencaddocument` DWG/DXF model. The web build uses Trunk and a separate
  parse/save worker. Sources: repository README and `Cargo.toml`,
  https://github.com/HakanSeven12/OpenCADStudio.
- **License:** GPL-3.0-or-later. This creates copyleft obligations for a combined
  distributed work; it needs a deliberate license decision before bundling.
- **Size:** v2026.52 web release zip is 109,257,693 bytes (~104 MiB) with SHA-256
  `4b3b8a747e2970527df5ad51bea52fed85b5c7d8d705d5e665d6aa0b2b8797e4`. We downloaded
  and verified it. After unzip it is about 304 MB, including a 223 MB WASM
  binary. This is not a lightweight widget. Release metadata:
  https://github.com/HakanSeven12/OpenCADStudio/releases/tag/v2026.52.
- **Formats:** DWG and DXF read/write, STEP AP203/AP214/AP242 import and exact
  B-rep export, STL export, SVG/OBJ/LandXML import, PDF plotting, IFC 2D plans.
  No IGES support was found in the README or dependency list.
- **Automation:** very strong on desktop and present on web.
  - Desktop: `--serve` JSONL, `--http` REST with OpenAPI and bearer token,
    `--mcp` stdio/HTTP MCP tools, 701 command names, `run`/`batch`, atomic
    undoable operations, event/history polling. Spec:
    https://github.com/HakanSeven12/OpenCADStudio/blob/main/docs/automation/API-SPEC.md.
  - Web: `window.wasmBindings.ocs_control_submit/take` and the
    `window.ocsControl.request()` wrapper. Requests include `open` with base64
    bytes, `save` with base64 replies, `entities_create`, transforms, undo/redo,
    plots, and command scripts. Hosts set
    `localStorage["opencadstudio.automation"]="1"` to suppress the startup
    dialog. Doc:
    https://github.com/HakanSeven12/OpenCADStudio/blob/main/docs/automation/web.md.
- **Embedding constraints:** the web build takes over the page window/canvas and
  is designed to be hosted as a whole app (for example under `/app/`), not
  mounted as a React component. Its public URL is `/app/`. It is single-threaded
  without COOP/COEP. Native plugins are not available on web. The project says it
  is under active development and gives warnings about conversion loss on some
  entities. Frequent weekly releases make API pinning important.
- **Practical use:** could be hosted as a separate same-origin `/app/` iframe or
  as a desktop sidecar driven over REST/MCP. That is a viable future optional
  workspace, but it adds ~300 MB of assets plus GPL obligations and an external
  process for full REST/MCP control.

## Findings: alternative agent-controlled browser CAD paths

- **OCCT in WebAssembly** (`opencascade.js`, `libcascade`, `occt-wasm`,
  `replicad`, `@bitbybit-dev/occt`) gives industrial B-rep geometry at roughly
  4-10 MB brotli depending on trimming, with LGPL-2.1 plus OCCT exception.
  Automation is cleanest when a Web Worker exposes a small JSON command schema
  and the document model stays in React state. `occt-wasm` / `libcascade` /
  `replicad` are current maintained options (versions from 2026 searches:
  occt-wasm 5.7.1, libcascade 3.1.0, replicad 1.2.0, OCCT 8.0.1).
- **CascadeStudio** (MIT) is the closest open reference for a browser CAD
  workbench with an agent API (`window.CascadeAPI`), using OCCT WASM and
  Three.js/Monaco.
- **Pure Rust kernels:** `truck` (Apache-2.0) is the most mature, but its STEP
  export of boolean results is documented as incomplete. `csgrs` is mesh CSG,
  not B-rep. Fornjot shut down in 2026. New entrants (`vcad`, `OpenGeometry`,
  `cadkit-kernel`) are worth watching but unproven for this release.
- **Decision:** do not add a heavy WASM kernel or Rust toolchain to this static
  release now. Build a small original 2D drafting workspace and command bus in
  TypeScript, while keeping the server-side CadQuery/Gmsh job path for real
  B-rep artifacts. A future step could add an OCCT WASM worker for true browser
  solid modeling if the 4-10 MB bundle budget and LGPL notices are approved.

## What was built in this branch

1. `src/lib/cadSketch.ts` — typed `aeroforge.cad-sketch.v1` document model with
   line, polyline, rectangle, circle, arc, text, and dimension entities; layers;
   deterministic atomic operations; undo/redo; measurement/bounds; JSON
   round-trip; ASCII DXF export and basic DXF import; SVG export.
2. `src/lib/cadStudioAgent.ts` — LLM/agent tool schema, idempotent JSON request
   dispatcher, and deterministic natural-language prompt parser for common
   drafting operations. No model is called by the app and no generated code runs.
3. `src/components/cad/CADStudioPanel.tsx` — interactive canvas workspace with
   tools, layers, snap/grid, pan/zoom, selection/drag move, command console,
   prompt box, import/export, and a `window.aeroforgeCadStudio` host API for
   browser automation.
4. Real Geometry and Export panels wired to the saved sketch and
   manifest-verified CAD job artifacts; the CAD Job panel publishes succeeded
   jobs and verifies artifact SHA-256 on download.
5. Production profile `cad-studio-v2` includes CAD Studio, Geometry, and Export
   alongside Wedge Verification. External engine execution stays disabled in the
   static release; a connected same-origin job service is required for server
   CAD jobs. Decision record: `docs/adr-002-cad-studio-v2.md`.

## Remaining integration option

If full OpenCADStudio DWG/STEP editing is required later, the clean path is an
optional same-origin or sidecar deployment with explicit GPL notices, pinned
release SHA-256, and a reviewed license decision. It should not be silently
inlined into this single-file release.
