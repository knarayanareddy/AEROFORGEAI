# Static release checklist (`validated-wedge-euler-v1`)

This checklist ships the narrow static browser release only. It is not a
release step for the durable service, external engines, or customer data.
The scope boundary is in [`docs/adr-001-initial-production-scope.md`](adr-001-initial-production-scope.md).

## Before you start

- [ ] The repository owner has chosen and added the project `LICENSE` file.
      This is still open; do not publish a public release without it.
- [ ] CI is green on the commit to release, including the `production-profile`
      job (stages the release and verifies checksums) and the `browser-e2e` job
      (runs the production Playwright test for CSP headers and the inline
      worker).

## Stage and verify the artifact

```sh
npm ci
npm run release:stage
(cd release/validated-wedge-euler-v1 && sha256sum -c SHA256SUMS)
```

`release/validated-wedge-euler-v1/` contains `index.html`, `_headers`,
`vercel.json`, and `SHA256SUMS`. The CSP hashes in `_headers` and
`vercel.json` belong to this exact `index.html`; rebuild and restage after any
change.

Local header check (serves the built `dist/` with `_headers` applied):

```sh
node scripts/serve-static.mjs --dir=dist --port=4174
curl -sI http://127.0.0.1:4174/ | grep -i content-security-policy
```

## Deploy

1. Deploy `release/validated-wedge-euler-v1/` to a static host over HTTPS that
   applies `_headers` (Netlify, Cloudflare Pages) or `vercel.json` (Vercel).
   Do not use a host that drops these files silently.
2. Confirm the response headers on the live URL:
   - `Content-Security-Policy` is present and contains `sha256-` hashes.
   - `Strict-Transport-Security`, `X-Content-Type-Options: nosniff`,
     `X-Frame-Options: DENY`, and `Referrer-Policy: no-referrer` are present.
3. Open the live site in a browser and confirm:
   - the banner shows `PRODUCTION SCOPE` and `validated-wedge-euler-v1`;
   - the navigation has only Mission Control and Wedge Verification;
   - Wedge Verification runs and reaches the exit-criterion message, with no
     worker fallback warning;
   - the browser console has no CSP errors.
4. State the scope boundary from `docs/adr-001-initial-production-scope.md` on
   the download page or in the release notes: browser benchmark only, no
   external CFD/CAD/FEA, no accounts or stored data, no certification.

## Publish

1. Tag the released commit `validated-wedge-euler-v1` and push the tag.
2. Create the release notes with the scope statement, the live URL, and the
   exact contents of `SHA256SUMS`.
3. Attach `index.html` and `SHA256SUMS` if the host does not provide a stable
   download. Users verify with `sha256sum -c SHA256SUMS`.

## After publishing

- [ ] Record the deployed URL and commit in the release notes.
- [ ] Check the live headers again after the first deploy.
- [ ] Do not expand the scope without the promotion gates in ADR-001.
