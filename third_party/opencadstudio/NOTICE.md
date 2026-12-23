# Third-party notice: OpenCADStudio reference assets

**Source:** https://github.com/HakanSeven12/OpenCADStudio
**Commit:** `c7165823ef078bdf88359cefcdc5b3467cd27bee` (HEAD on 2026-12-23)
**Retrieved:** 2026-12-23
**License:** GNU General Public License v3.0 (`LICENSE` in this directory;
the project README states GPL-3.0).

The files below are unmodified copies from the upstream repository at the
commit above. They are kept as reference material for AeroForge interface,
automation, and plugin work. They are **not** compiled into, imported by, or
distributed inside AeroForge's single-file browser bundle.

A separate pinned OpenCADStudio web build (`v2026.52`, release commit
`a9f1cba740f1cf0665d356f4d4ab710a8258600b`) can be fetched with
`npm run fetch:opencadstudio-web` into gitignored `vendor/opencadstudio-web/`.
That directory carries its own upstream `LICENSE` file, which is served at
`/app/LICENSE` when the workspace is installed. The fetched build is embedded
as a separate GPL-3.0-or-later program, is not part of the AeroForge bundle,
and is not committed. The root [`THIRD-PARTY-NOTICES.md`](../../THIRD-PARTY-NOTICES.md)
records the explicit license and source notice for both the fetched build and
these reference files.

| Local path | Upstream path | Bytes |
| --- | --- | --- |
| `LICENSE` | `LICENSE` | 35149 |
| `src/rest_openapi.json` | `src/rest_openapi.json` | 26136 |
| `docs/automation/API-SPEC.md` | `docs/automation/API-SPEC.md` | 58654 |
| `docs/automation/README.md` | `docs/automation/README.md` | 75575 |
| `docs/automation/native.md` | `docs/automation/native.md` | 12003 |
| `docs/automation/web.md` | `docs/automation/web.md` | 7720 |
| `docs/plugin-architecture.md` | `docs/plugin-architecture.md` | 89203 |
| `docs/plugin-template/plugin.toml` | `docs/plugin-template/plugin.toml` | 857 |
| `plugins/registry.json` | `plugins/registry.json` | 4205 |
| `plugins/README.md` | `plugins/README.md` | 1878 |
| `docs/commands-reference.md` | `docs/commands-reference.md` | 109413 |

Total: 11 files, about 418 KB.

The added `docs/commands-reference.md` has SHA-256
`9b33c723da336e9a2b9b282273064e407b97e53a5d8df17f3f6be67a9370f127` and is
byte-identical at commit `c7165823ef078bdf88359cefcdc5b3467cd27bee` and at
upstream HEAD `55a31363f42e135e7408dd142f41da2031dfc6d4` (2026-12-23). The
document itself states it was generated from OpenCADStudio command registry
commit `f664c42` (2026-11-02).

Modifications: none. Only the directory layout under `third_party/opencadstudio/`
mirrors the upstream relative paths.

The AeroForge owner states that the OpenCADStudio license situation is handled.
No legal review was performed as part of this intake. Any distribution that
includes OpenCADStudio code, binaries, or derived assets must include the
applicable GPL-3.0 notices and source offer required by that license.
