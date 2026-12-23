# OpenCADStudio plugin and external-editor integration assessment

**Status date:** 2026-12-23
**Status:** Assessment and plan only. No OpenCADStudio binary, plugin, or
adapter is included in AeroForge.
**Applies to:** `cad-studio-v2` static browser release, same-origin job service
(`docs/same-origin-job-service.md`), and optional future CAD editing workflows.

## Short answer

OpenCADStudio is a good optional **external editor and automation sidecar** for
DWG/DXF and STEP/B-rep editing. It is a poor fit for bundling into the
single-file React production release: it is GPL-3.0-or-later, the web build is
about 104 MiB zipped with a 223 MB WASM binary, it takes over the page, and the
browser build does not load native plugins.

Recommended path: keep AeroForge as the CAD builder of record, and add a future
same-origin backend bridge from AeroForge `/v1` routes to a locally configured
OpenCADStudio desktop REST/MCP endpoint on loopback. The browser never talks to
loopback, never receives the OpenCADStudio token, and never overwrites a
manifest-verified input artifact. Every edit produces a new hashed artifact.

Native OpenCADStudio plugins (Rust `cdylib` packages) are a separate option.
They would let OpenCADStudio users call AeroForge from inside OpenCADStudio.
They do not replace the AeroForge browser editor and need their own repository
and license decision.

## Two meanings of "plugin"

1. **OpenCADStudio native plugin.** A package with `plugin.toml` plus a native
   library (`cdylib`). The OpenCADStudio host spawns itself as
   `--ocs-plugin-runner <socket> <cdylib>`, loads the library in a child
   process, and exchanges IPC messages over a local socket. The plugin compiles
   against the versioned `ocs_plugin_api` crate. The host checks `ApiVersion`,
   and from API v4 also checks `rustc_version` and `acadrust_source` metadata.
   Native plugins exist only in the desktop build; the browser build shows a
   desktop-download notice. Process isolation limits crash blast radius but is
   not a security sandbox. Sources: OpenCADStudio `docs/plugin-architecture.md`,
   repository README.
2. **AeroForge using OpenCADStudio as an external editor.** AeroForge sends an
   exported STEP/DXF artifact to a user-run or sidecar OpenCADStudio instance
   through its automation surfaces, reads edits back, and records a new
   artifact. This needs no OpenCADStudio plugin code. Sources: OpenCADStudio
   automation README (`--serve`, `--http`, `--mcp`, web control API).

The rest of this document treats both meanings. Option C covers meaning 1;
option A covers meaning 2.

## Integration options

| Option | What it is | Pros | Cons / limits | License and size | Security notes |
| --- | --- | --- | --- | --- | --- |
| **A. Optional desktop sidecar via same-origin bridge** (recommended for DWG/STEP editing) | AeroForge backend route `/v1/cad/editor/...` proxies to OpenCADStudio `--http` REST (loopback) or `--mcp --http`; server holds the OCS bearer token. OpenCADStudio edits job artifacts and returns STEP/DXF/DWG with SHA-256. | Full native editing, DWG/DXF/STEP B-rep support, OpenAPI at `GET /api/v1/openapi`, existing OIDC/RBAC/project gates reused, browser stays static. | Needs a running desktop process or sidecar; operations are local, not multi-user cloud editing; needs staging tests and GPL review for distribution. | GPL-3.0-or-later applies to the separate OCS program; AeroForge stays MIT if OCS is aggregated as a separate program, but counsel must confirm. OCS installer is downloaded separately, not bundled. | Loopback bind only; bearer token stays on the server; work-folder confinement (`OPENAEC_BEHEERD=1` + `OPENAEC_MAP`); audit events; job artifacts immutable. |
| **B. Separate same-origin `/app/` iframe of the web build** | Serve the OpenCADStudio web app under its own path and open it in an iframe. | Strong browser automation (`window.ocsControl.request()`, `localStorage['opencadstudio.automation']='1'`), no native install. | Takes over its page/window, no React embedding API; about 104 MiB zip / 304 MB unzipped / 223 MB WASM for v2026.52; needs its own CSP/frame policy and assets; weekly releases need pinning. | GPL-3.0-or-later; distributing it with the release changes the combined-work analysis and adds ~300 MB. | Cross-frame control is same-origin only if hosted same-origin; do not loosen CSP; keep the automation flag scoped to the iframe origin. |
| **C. Author an OpenCADStudio native plugin** | Separate optional Rust repo: a `cdylib` plugin that calls an AeroForge API (for example, import a job artifact, send an edited model back). | Native OpenCADStudio ribbon commands; out-of-process crash isolation; versioned `ocs_plugin_api`; independent release cycle. | Must match `ApiVersion`, `rustc_version`, and `acadrust_source`; extra Rust toolchain and release pipeline; only useful to OpenCADStudio desktop users; browser build cannot load it. | GPL-3.0-or-later plugin; would live in its own optional repo with its own license and API pin. | Plugin install is native code execution; no sandbox; use a curated or manual install, signed releases, no automatic install. |
| **D. Bundle or vendor OpenCADStudio into the release** | Inline the WASM build or ship native binaries in the static release. | One artifact. | No React embedding API, page takeover, ~300 MB payload, conflicts with the single-file offline release, copyleft on the combined work. | Rejected: GPL-3.0-or-later plus size. | Rejected: expands the trusted computing base and release attack surface. |

Option A is the only path that improves editing without changing the static
browser release. Option B remains a future optional workspace only after a
license and size decision. Option C is separate ecosystem work.

## Adapter contract for option A (desktop sidecar)

The browser must never call `127.0.0.1:<ocs-port>` directly. The same-origin
AeroForge backend owns the OCS base URL and the OCS bearer token, for example
`AEROFORGE_CAD_EDITOR_URL=http://127.0.0.1:8090/api/v1` and
`AEROFORGE_CAD_EDITOR_TOKEN` in a Kubernetes Secret or approved secret manager.
The editor feature stays disabled unless both are set and the existing
production API gates pass.

### Browser-to-AeroForge route

Add authenticated routes under `/v1/cad/editor/...` with the same OIDC bearer,
`X-Project-ID` single-project scope, engineer/admin role, and project-membership
checks as `/v1/jobs` and `/v1/cad/intent` (`docs/same-origin-job-service.md`).
The browser calls only relative same-origin paths. The host adapter
(`window.aeroforgeJobService`) supplies the OIDC token as it does for jobs.

### AeroForge-to-OpenCADStudio operations

| AeroForge action | AeroForge route | OpenCADStudio REST call (loopback, server-held bearer) | Result rules |
| --- | --- | --- | --- |
| Check editor readiness | `GET /v1/cad/editor/ready` | `GET /api/v1/ready`, `GET /api/v1/capabilities` | Show version/capabilities; fail closed when unreachable. |
| Open job artifact | `POST /v1/cad/editor/sessions` with `{jobId, artifactName}` | `POST /api/v1/documents` then `GET /api/v1/state` or the OCS-managed open call for the staged file path | Server fetches the artifact from object storage, verifies the manifest SHA-256, stages it in the OCS work folder, never writes into the original job directory. |
| Read document state | `GET /v1/cad/editor/sessions/{id}` | `GET /api/v1/state`, `GET /api/v1/entities` | Return summary/state only; no filesystem paths or token. |
| Apply edit | `POST /v1/cad/editor/sessions/{id}/edits` | `POST /api/v1/entities`, `POST /api/v1/entities/transform`, `POST /api/v1/commands` (plus `/api/v1/undo`, `/redo` as needed) | Typed edit envelope; allowlist of operations; no arbitrary command shell; one undo group per edit. |
| Export edited artifact | `POST /v1/cad/editor/sessions/{id}/export` with `{format}` (`step`, `dxf`, `dwg`) | `POST /api/v1/save` to a new server-chosen path inside the work folder, then read bytes | Server computes SHA-256, stores a new immutable artifact/record linked to the source job, and returns the hash to the browser. Never overwrite the input artifact. |
| Close session | `DELETE /v1/cad/editor/sessions/{id}` | Close/discard the staged document | Remove temporary files; keep audit records. |

Rules:

- `jobId` and `artifactName` are validated against the job manifest. Only
  succeeded jobs and manifest-declared artifacts are openable.
- Server-generated paths only. Request input never supplies a filesystem path
  or command string.
- Loopback-only OpenCADStudio binding is required. Reject any configured URL
  that is not loopback (`127.0.0.1`/`::1`).
- Streamable HTTP MCP (`--mcp --http HOST:PORT`) can replace REST for the same
  bridge if the server needs MCP `ocs_read`/`ocs_execute` semantics instead of
  REST; pick one transport per deployment and pin it.
- Web automation (`window.ocsControl.request()` and
  `localStorage['opencadstudio.automation']='1'`) applies only to option B and
  must not be used as a hidden backend dependency.
- Write a `cad.editor.*` audit event for open, edit, export, and denied
  requests (same pattern as `cad.intent.parse`).

## Security and licence gates

Before enabling option A on any staging or production host:

1. **License review.** Get counsel to confirm how GPL-3.0-or-later
   OpenCADStudio is distributed relative to AeroForge (separate program vs
   combined work), and publish third-party notices. Do not link OCS libraries
   into AeroForge code.
2. **Version pinning.** Pin an exact OpenCADStudio release and verify its
   SHA-256 (v2026.52 web zip SHA-256
   `4b3b8a747e2970527df5ad51bea52fed85b5c7d8d705d5e665d6aa0b2b8797e4` is the
   only release verified earlier; a desktop release must be pinned the same
   way). Record SBOM and binary provenance.
3. **Loopback and token handling.** OCS REST/MCP binds loopback only; the
   bearer token lives on the server, never in the browser, HTML, logs, or
   `localStorage`.
4. **Work-folder confinement.** Run OCS in managed mode
   (`OPENAEC_BEHEERD=1` with `OPENAEC_MAP=<work-folder>`); reject paths outside
   it; do not enable untrusted plugin marketplace installs by default.
5. **Immutable artifacts.** Open reads a verified copy. Export writes a new
   hashed artifact and record. Require user confirmation before replacing the
   active part or downloading a new revision.
6. **Process limits.** Run OCS as a separate unprivileged process or pod with
   CPU/memory/time limits, no ambient cluster credentials, and audit logs.
   OpenCADStudio plugins run native code in child processes; process isolation
   is not a sandbox.
7. **Same-origin policy.** Keep all browser traffic on `/v1` with the existing
   CSP. Do not expose the OCS port through ingress or relax CORS.

## Phased plan and acceptance gates

**Phase 1 — contract and docs only (current).** This document plus a small
adapter schema review. Gate: no release UI claim and no enabled flag.

**Phase 2 — AeroForge backend bridge with a fake OCS server.** Implement
`/v1/cad/editor/*` with OIDC/RBAC/project gates, loopback URL check, work-folder
rules, and audit events, tested against a local fake REST server. Gate: auth
failure tests, path-traversal tests, artifact-hash tests, and audit tests pass;
production flag stays off by default.

**Phase 3 — staging against a pinned desktop build.** Run OpenCADStudio
desktop on a reviewed staging workstation or sidecar with `--http` and managed
mode. Open a succeeded `mounting-bracket-3d` STEP or `wedge-2d` DXF, transform
or add one entity, export STEP/DXF, and confirm the returned SHA-256 matches the
downloaded bytes and differs from the input. Gate: staging checklist output,
license sign-off, and an operator handoff update.

**Phase 4 — optional UI.** Add an "Edit in OpenCADStudio" action only when the
service reports ready and the flag is enabled. Keep CAD Studio and the job
templates as the default paths. Gate: browser test for disabled/fail-closed
path plus a mock-server test for the enabled path, mirroring
`e2e/production-profile.spec.ts`.

**Phase 5 — optional separate native plugin (option C).** Only if requested.
Separate repository, license file, API version pin, signed releases, and no
bundling into AeroForge.

## Not verified in this sandbox

- No OpenCADStudio desktop or web release is installed or executed here; no
  bridge code exists yet.
- The desktop REST/MCP endpoints, managed-mode behavior, and plugin runner were
  not exercised against a binary. Facts about them come from the project's
  documentation (sources below).
- No GPL legal review has been done. No staging host, Kubernetes cluster,
  OIDC provider, or container runtime was used.
- No npm dependency was added and no code was changed by this assessment.

## Sources

- OpenCADStudio repository README (features, formats, automation commands,
  plugin statement, GPL-3.0 license):
  https://github.com/HakanSeven12/OpenCADStudio
- OpenCADStudio plugin architecture:
  https://github.com/HakanSeven12/OpenCADStudio/blob/main/docs/plugin-architecture.md
- OpenCADStudio automation API (`--serve`, `--http` loopback REST, `--mcp`,
  managed mode, web control):
  https://github.com/HakanSeven12/OpenCADStudio/blob/main/docs/automation/README.md
- OpenCADStudio automation web notes:
  https://github.com/HakanSeven12/OpenCADStudio/blob/main/docs/automation/web.md
  (referenced by the automation README)
- AeroForge prior research and release decision:
  [`docs/cad-studio-research.md`](cad-studio-research.md),
  [`docs/adr-002-cad-studio-v2.md`](adr-002-cad-studio-v2.md),
  [`docs/same-origin-job-service.md`](same-origin-job-service.md)
- OpenCADStudio v2026.52 release metadata (size and SHA-256 recorded in
  `docs/cad-studio-research.md`):
  https://github.com/HakanSeven12/OpenCADStudio/releases/tag/v2026.52
