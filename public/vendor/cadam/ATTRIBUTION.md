# CADAM / OpenSCAD WASM attribution

AeroForge vendors the unmodified OpenSCAD WebAssembly runtime from CADAM for
local, in-browser 3-D model compilation.

- Source project: [Adam-CAD/CADAM](https://github.com/Adam-CAD/CADAM)
- Source files (branch `master`):
  - `src/vendor/openscad-wasm/openscad.js`
  - `src/vendor/openscad-wasm/openscad.wasm`
  - `src/vendor/openscad-wasm/openscad.d.ts`
  - `src/vendor/openscad-wasm/SOURCE-OFFER.txt`
- CADAM license: GNU General Public License v3.0 (`LICENSE` in this folder).
- Runtime provenance: OpenSCAD `2025.03.25.wasm24456` (git `ce5039f8a`),
  licensed under GNU GPL v2 or later. See `SOURCE-OFFER.txt` for the upstream
  binary and source locations.
- Files were fetched from the CADAM repository and are otherwise unchanged.
  SHA-256 at vendoring (2026-12-23):
  - `openscad.js`: `904a47f29e63afb597bedef747da3b457d8ea17cc793c462c6c8b444e918a62e`
  - `openscad.wasm`: `f72ce246c02c0e501990837102be383326b153fd761774ebfacce5c80c5ecf26`
  - `openscad.d.ts`: `80646b3d7b0ca0dbf50e324acbc9772674603765b5ca094dc3837db8529ebe70`
  - `SOURCE-OFFER.txt`: `cc5bfe683c1e6ca9c4e1d4d088ce7a5f0eed330841937c93389437a09f0394ca`
  - `LICENSE`: `26afaefb6936a6b85701504779c443a85d3c58cb0f1b9b26410dfd3b4ad26c06`
- Permission record: the repository owner states that a license agreement has
  been reached with the CADAM maintainers for this use. This file records the
  source and attribution; it is not a separate legal opinion.

The runtime is served only from the same origin under `/vendor/cadam/`. It makes
no runtime network call away from that origin. The OpenSCAD source string is
provided by the user in the browser; no model-generated code executes.
