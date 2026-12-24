# Third-party notices

**Status date:** 2026-12-24

This file lists third-party works used by or distributed with AeroForge. The
AeroForge repository itself has no project-level LICENSE file; this notice does
not change the license of AeroForge's own code. No legal review has been
performed.

**Owner permission record (2026-12-24):** the AeroForge owner states that a
licence agreement has been reached with the CADAM and OpenCADStudio maintainers
and reaffirmed on 2026-12-24 that use of their assets and engines is legal. This
statement covers CADAM and OpenCADStudio only. It does not extend to Solidcraft
or any other project; Solidcraft assets remain under MIT OR Apache-2.0 as stated
below.

## CADAM / OpenSCAD WASM

- **Work:** CADAM browser 3-D modeller and its vendored OpenSCAD WebAssembly
  runtime
- **Upstream:** https://github.com/Adam-CAD/CADAM (branch `master`)
- **License:** CADAM is GPL-3.0. OpenSCAD is GPL-2.0-or-later (OpenSCAD
  `2025.03.25.wasm24456`, git `ce5039f8a`); the vendored binaries are
  distributed as part of CADAM's GPLv3 combined work.
- **Vendored files:** `public/vendor/cadam/` contains the unmodified
  `openscad.js`, `openscad.wasm`, `openscad.d.ts`, `LICENSE`, and
  `SOURCE-OFFER.txt`. Production releases stage these under `vendor/cadam/`
  with SHA-256 checksums in `SHA256SUMS`.
- **Notices and source offer:** `public/vendor/cadam/ATTRIBUTION.md` and
  `public/vendor/cadam/SOURCE-OFFER.txt`. The OpenSCAD source and binary
  provenance links are in the source offer.
- **Use:** a short-lived browser Web Worker compiles user-supplied OpenSCAD
  source to STL locally. It makes no remote network call.
- **Owner statement:** the owner states that a licence agreement with the CADAM
  maintainers is in place (reaffirmed 2026-12-24). Keep the GPL notices and
  source offer with redistributed copies.

## OpenCADStudio

- **Work:** OpenCADStudio CAD application, reference documentation, and web
  build
- **Upstream:** https://github.com/HakanSeven12/OpenCADStudio
- **Pinned web release:** `v2026.52` (release commit
  `a9f1cba740f1cf0665d356f4d4ab710a8258600b`, source archive at
  https://github.com/HakanSeven12/OpenCADStudio/tree/v2026.52)
- **Pinned reference commit:** `c7165823ef078bdf88359cefcdc5b3467cd27bee`
- **License:** GNU General Public License version 3 or later
  (`GPL-3.0-or-later`). Copyright OpenCADStudio contributors.
- **License text:** [`third_party/opencadstudio/LICENSE`](third_party/opencadstudio/LICENSE).
  The fetched web build also contains its own copy at
  `vendor/opencadstudio-web/LICENSE`, served at `/app/LICENSE` when the
  workspace is installed.
- **Reference assets:** [`third_party/opencadstudio/`](third_party/opencadstudio/NOTICE.md)
  contains 11 unmodified upstream reference files (LICENSE, REST OpenAPI spec,
  automation docs, plugin docs, and the generated command reference).
- **Embedded web workspace:** `npm run fetch:opencadstudio-web` downloads the
  pinned `OpenCADStudio-v2026.52-web.zip` release asset (109,257,693 bytes,
  SHA-256 `4b3b8a747e2970527df5ad51bea52fed85b5c7d8d705d5e665d6aa0b2b8797e4`)
  into the gitignored `vendor/opencadstudio-web/` directory. AeroForge serves
  that separate program same-origin at `/app/` and `/opencadstudio/`, and embeds
  it in an iframe only when the user opens or hands off to it. The web build is
  not part of AeroForge's single-file production bundle and is not committed to
  the repository. It is a separate GPL-3.0-or-later program; a combined
  deployment that includes it must keep its license, notices, and source offer.
- **Generated provenance files:** the fetch script writes `VERSION.json` and
  `SOURCE-OFFER.txt` and copies this notice to
  `vendor/opencadstudio-web/THIRD-PARTY-NOTICES.md`. Run
  `npm run verify:production-assets` to check the vendored assets.
- **Modifications:** none. AeroForge does not modify the upstream web build or
  the reference files. AeroForge's own original code that talks to the web build
  is in `src/lib/ocsHandoff.ts` and
  `src/components/cad/OpenCADStudioWorkspace.tsx`.
- **Source offer:** the pinned release and reference commit links above point
  to the corresponding source. Anyone redistributing a copy of the fetched web
  build must keep the GPL-3.0-or-later license text, copyright notices, and
  source offer with it.

The AeroForge owner states that a licence agreement with the OpenCADStudio
maintainers is in place (reaffirmed 2026-12-24) and that the OpenCADStudio
license situation is handled. This notice records the facts of the integration;
it is not a legal opinion.

## Solidcraft render catalog

- **Work:** selected excerpts of the SolidCraft runtime render catalog
  (`materials.json`, `lighting.json`, `quality-presets.json`,
  `capabilities.json`)
- **Upstream:** https://github.com/tangency-labs/solidcraft
- **Pinned commit:** `d6788740ea3ed1576cd618538128109ee891b7ad`
- **License:** MIT OR Apache-2.0, at your option. Copyright (c) 2026 SolidCraft
  contributors. This project is not covered by the CADAM/OpenCADStudio licence
  agreement.
- **Files:** `src/assets/solidcraft/render-catalog/` contains the selected JSON
  excerpts, `NOTICE.md`, `LICENSE-MIT.txt`, and `LICENSE-APACHE.txt`. Only
  catalog data is included; no Solidcraft brand artwork, logo, icon, font,
  binary, or code is used.
- **Modifications:** selected catalog entries are copied verbatim; unselected
  entries were removed to keep the bundle small. See `NOTICE.md` for the exact
  upstream source files.

## Other dependencies

Python and JavaScript dependencies keep their own license files in their
packages and images. CadQuery/OpenCascade and Gmsh licenses remain a separate
distribution review item, as noted in `docs/cad-vertical-status.md`.
