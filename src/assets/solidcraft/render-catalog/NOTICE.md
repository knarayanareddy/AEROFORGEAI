# Solidcraft render catalog excerpts

The JSON files in this folder are small excerpts of the real Solidcraft runtime
render catalog exports. They are data only for the AeroForge STL preview theme
presets: material names and descriptions, lighting descriptions and reference
EV contribution policies, the Q-001 interactive quality preset, and the
capability records referenced by the selected entries.

**Source:** <https://github.com/tangency-labs/solidcraft>
**Source commit:** `d6788740ea3ed1576cd618538128109ee891b7ad` (2026-12-23)
**Upstream files (unmodified selected entries):**

- <https://raw.githubusercontent.com/tangency-labs/solidcraft/d6788740ea3ed1576cd618538128109ee891b7ad/assets/render/catalog/materials.json>
  — `MAT-001`, `MAT-021`, `MAT-041`
- <https://raw.githubusercontent.com/tangency-labs/solidcraft/d6788740ea3ed1576cd618538128109ee891b7ad/assets/render/catalog/lighting.json>
  — `LUZ-001`, `LUZ-002`, `LUZ-003`
- <https://raw.githubusercontent.com/tangency-labs/solidcraft/d6788740ea3ed1576cd618538128109ee891b7ad/assets/render/catalog/quality-presets.json>
  — `Q-001`
- <https://raw.githubusercontent.com/tangency-labs/solidcraft/d6788740ea3ed1576cd618538128109ee891b7ad/assets/render/catalog/capabilities.json>
  — capabilities referenced by the selected material and lighting entries

`metadata` and each selected `items` entry are copied verbatim from the source
commit. Unselected entries were removed to keep the browser bundle small.

**License:** MIT OR Apache-2.0, at your option. Copyright (c) 2026 SolidCraft
contributors. The full license texts are in `LICENSE-MIT.txt` and
`LICENSE-APACHE.txt`. No Solidcraft branding, logo, app icon, interface icon
artwork, fonts, binaries, or code are included; the Solidcraft Brand Licence
applies only to those excluded brand and artwork assets.

The upstream catalog describes itself as conceptual visual-appearance recipes,
not measured material data or engineering qualifications. AeroForge's Canvas
preview uses simplified deterministic Lambert and Blinn-Phong shading; it does
not execute the catalog's path-tracing capabilities or claim Solidcraft visual
parity.
