# Third-party notices

**Status date:** 2026-12-23

This file lists third-party works used by or distributed with AeroForge. The
AeroForge repository itself has no project-level LICENSE file; this notice does
not change the license of AeroForge's own code. No legal review has been
performed.

## OpenCADStudio

- **Work:** OpenCADStudio CAD application and documentation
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
  the repository.
- **Modifications:** none. AeroForge does not modify the upstream web build or
  the reference files. AeroForge's own original code that talks to the web build
  is in `src/lib/ocsHandoff.ts` and
  `src/components/cad/OpenCADStudioWorkspace.tsx`.
- **Source offer:** the pinned release and reference commit links above point
  to the corresponding source. Anyone redistributing a copy of the fetched web
  build must keep the GPL-3.0-or-later license text, copyright notices, and
  source offer with it.

The AeroForge owner states that the OpenCADStudio license situation is handled.
This notice records the facts of the integration; it is not a legal opinion.

## Other dependencies

Python and JavaScript dependencies keep their own license files in their
packages and images. CadQuery/OpenCascade and Gmsh licenses remain a separate
review item for any distribution, as noted in `docs/cad-vertical-status.md`.
