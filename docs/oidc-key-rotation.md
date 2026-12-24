# OIDC JWKS and production secret rotation

**Status date:** 2026-12-24
**Applies to:** the production API in `integration/aeroforge_integration/`, the
`aeroforge-oidc-jwks` and `aeroforge-production-secrets` Secrets, and
`deploy/k8s/production/`.

This runbook covers rotation of the OIDC signing key/JWKS file and the other
production secrets. The local tests and validator run without a cluster. The
cluster commands below were not run in the source sandbox because it has no
container runtime, cluster, or identity provider. Record the real output on the
staging cluster before rollout.

## How the API reloads JWKS

`integration/aeroforge_integration/oidc.py` reads only the mounted file
`/var/run/aeroforge/oidc/jwks.json` (`AEROFORGE_OIDC_JWKS_FILE`). It never
fetches keys from a URL.

- The API reloads the file when the mounted file changes (inode, mtime, or
  size), when a token uses an unknown `kid` (one bounded reload attempt per
  request), and at least every 300 seconds.
- A reload is atomic. If the new file is missing, is over 1 MiB, is invalid
  JSON, or contains no usable key, the API keeps the previous valid key set and
  logs a warning without key material. The service stays up and continues to
  accept tokens for the previous keys.
- Reloads are thread-safe. Concurrent requests see either the full previous key
  set or the full new key set.
- Only public RSA/EC keys with `alg` `RS256` or `ES256` and a `kid` are used.
  Unknown roles are dropped. Private key fields, duplicate key ids, symmetric
  `oct` keys, and unsupported algorithms are rejected.
- A removed key stops validating after the next detected file change or the
  300-second refresh, whichever comes first. A new key starts validating on
  the next request with that `kid` after the mounted file updates.
- `authorizationEndpoint` and token/nonce flows in the browser are unchanged.
  Reloading keys does not change issuer, audience, tenant, role, or project
  checks.

## Before you rotate

1. Never place a private key, client secret, database DSN, S3 secret, or access
   token in the repository, a ConfigMap, a command argument, or a shell
   variable that is echoed. Work in a private temporary directory with
   `umask 077`, and delete temporary files after use.
2. Export only the **public** JWKS document from the identity provider (Dex,
   Keycloak, or another OIDC provider). Confirm it contains the old and new
   public signing keys during overlap.
3. Validate the document before touching the cluster:

   ```sh
   python3 scripts/check-oidc-jwks.py /path/to/jwks.json
   ```

   Expected result: `OIDC JWKS: PASS (...)` and exit code 0. The validator
   rejects private fields (`d`, `p`, `q`, `dp`, `dq`, `qi`, `oth`, `k`),
   symmetric keys, duplicate `kid` values, and unsupported `kty`/`alg` values.
   It prints key ids and algorithms only. Add `--json` for a machine-readable
   report without key material.

## Rotate the OIDC signing key and `aeroforge-oidc-jwks` Secret

Use an overlap window so tokens signed by the old key remain valid while the
provider starts signing with the new key.

1. **Create the new signing key at the identity provider.** Keep the old key
   active for signing and publish both public keys in the provider JWKS.
2. **Export the provider JWKS** to a private file and validate it with the
   command above. Confirm both the old and new `kid` values are present.
   Keep a backup of the old public JWKS file for rollback (public keys only).
3. **Update the `aeroforge-oidc-jwks` Secret without putting values in command
   arguments.** Use `--from-file` with the validated file:

   ```sh
   kubectl -n aeroforge create secret generic aeroforge-oidc-jwks \
     --from-file=jwks.json=/path/to/jwks.json \
     --dry-run=client -o yaml |
     kubectl apply -f -
   ```

   Do not use `--from-literal` for key material or paste key JSON into shell
   history. Prefer the approved external secret manager if the cluster uses one.
4. **Wait for kubelet to project the updated Secret** (usually under 60
   seconds) and for the API to reload. The API checks the file on the next
   authenticated request and refreshes at least every 300 seconds. To reload
   immediately, restart the API pods in a rolling update:

   ```sh
   kubectl -n aeroforge rollout restart deployment/aeroforge-api
   kubectl -n aeroforge rollout status deployment/aeroforge-api --timeout=5m
   ```

   Confirm the API logs show `OIDC JWKS reloaded: N usable key(s)` and that
   `/health/ready` still returns 200 with `ready: true`. Do not print the
   Secret contents.
5. **Switch the identity provider to sign new tokens with the new key.**
   Verify a fresh sign-in and API request succeed with the new `kid`. Verify a
   token signed by the old key is still accepted during the overlap window.
6. **Remove the old public key from the provider JWKS.** Export and validate
   the remaining JWKS again, then update the Secret using the same `--from-file`
   pattern. Wait for kubelet projection and the reload (or restart the API
   pods). Verify:
   - new tokens with the new `kid` are accepted;
   - old tokens signed by the removed `kid` now return 401;
   - a browser sign-in completes and the CAD Job panel is enabled.
7. **Rollback:** restore the previous provider JWKS and Secret from the public
   backup, validate it with `check-oidc-jwks.py`, re-apply it with the
   `--from-file` pattern, and restart the API pods if immediate rollback is
   needed. If the provider already replaced its signing key, restore that key
   configuration at the provider first so tokens and JWKS agree.

Commands that inspect the mounted file can print only its validation result,
never the whole file:

```sh
kubectl -n aeroforge exec deployment/aeroforge-api -- \
  python3 /path/to/check-oidc-jwks.py /var/run/aeroforge/oidc/jwks.json
```

If the validator is not inside the API image, copy the public file to a
private temporary directory with `kubectl cp` and run the repository script
locally. Do not copy or print private keys.

## Rotate other production secrets

All API, worker, and migration containers read
`aeroforge-production-secrets` through `envFrom`. Env values are fixed at
container start, so a Secret change needs a rollout (or a new pod/Job) to take
effect. Prefer the approved secret manager or external-secret controller; if
you update a Secret manually, create temporary files under `umask 077`, use
`kubectl create secret ... --from-file=... --dry-run=client -o yaml | kubectl
apply -f -`, and delete the temporary files afterward. Never put secret values
in command arguments.

### PostgreSQL DSN (`AEROFORGE_STORAGE_URL`)

1. Back up PostgreSQL and confirm the restore procedure before changing the
   role password or endpoint.
2. Prefer a maintenance window. If only the password changes, coordinate the
   database change and the pod rollout: existing connections keep working until
   they reconnect, while new pods need the new DSN.
3. Put the new DSN in a private file as `AEROFORGE_STORAGE_URL=postgresql://...`
   and update the Secret with `--from-file=AEROFORGE_STORAGE_URL=/private/file`.
4. Roll out API and worker:

   ```sh
   kubectl -n aeroforge rollout restart deployment/aeroforge-api deployment/aeroforge-worker
   kubectl -n aeroforge rollout status deployment/aeroforge-api --timeout=5m
   kubectl -n aeroforge rollout status deployment/aeroforge-worker --timeout=5m
   ```

5. Verify `/health/ready` reports `ready: true`, worker logs show the durable
   loop running (not the disabled-gate exit), and a test job can be submitted.
   A finished `aeroforge-migrate` Job keeps its old environment; create a new
   one-shot Job only for a later migration, never by editing the finished Job.
6. On failure, restore the previous DSN Secret and roll out again. If the
   database password already changed, restore that password or fix the DSN
   before the next pod starts.

### S3-compatible credentials (`AEROFORGE_S3_ACCESS_KEY`, `AEROFORGE_S3_SECRET_KEY`, optional session token/endpoint/region)

1. Create the new access key at the object store while the old key is still
   active. Do not print the secret access key.
2. Update `aeroforge-production-secrets` with the new values using private
   files and `--from-file`, then roll out API and worker.
3. Verify `/health/ready` confirms artifact store reachability. Submit a test
   job, confirm artifact upload and manifest download work, and check the API
   and worker logs for storage errors.
4. Deactivate and delete the old access key only after the new pods are healthy
   and the test job succeeds. One worker pod may briefly run with the old
   environment during rollout; use overlapping keys until the rollout ends.
5. Roll back by restoring the previous Secret and rolling out again; keep the
   old key active until rollback is no longer needed.

### KMS/HSM signing key reference (`AEROFORGE_SIGNING_KEY_REF`)

1. Create the new KMS/HSM key and grant the API and worker principals only the
   required sign/verify permissions.
2. Update `AEROFORGE_SIGNING_KEY_REF` in the reviewed ConfigMap overlay (it is
   a reference, not secret material). Keep the old key available for verifying
   existing signatures; do not delete it during the overlap.
3. Apply the reviewed overlay and roll out the API and worker. Verify a signed
   test bundle is produced and verifies with the new key reference, and that
   existing evidence still verifies with the old key.
4. Record the new key ARN/URI and rotation date in the operations log. Roll
   back by restoring the previous ConfigMap value and roll-out; keep the old key
   enabled until the rollback window closes.

### Metrics token (`AEROFORGE_METRICS_TOKEN`, if enabled)

If the deployment enables the API `/metrics` endpoint with a bearer token:

1. Generate a new high-entropy token locally into a private file; do not pass it
   as a command argument.
2. Update `AEROFORGE_METRICS_TOKEN` in `aeroforge-production-secrets` with
   `--from-file`, roll out the API, and update the Prometheus scrape credential
   to the same value.
3. Verify the scrape target is up and old tokens are rejected (401). Roll back
   by restoring the previous Secret and scrape credential together.

### Secret refresh and backup notes

- Kubernetes Secret volume projection and env injection are different: the
  JWKS file is a volume mount and reloads without a restart (subject to the
  detection/TTL above); env-based secrets require a pod rollout.
- Back up Secret metadata and rotation dates in the approved secret manager, not
  in Git. A database backup is not a substitute for a secret backup, and a
  secret backup is not a restore of PostgreSQL. Test both.
- After any restore or credential change, run the staging checks: API
  `/health/ready`, web `/healthz`, migration/schema state, JWKS validation, a
  browser OIDC sign-in, and a real job that writes and downloads an artifact.

## Local verification and limits

Local checks run in this sandbox with the locked Python environment:

```sh
PYTHONPATH=integration python3 -m unittest \
  integration.tests.test_oidc_key_rotation \
  integration.tests.test_config_oidc -v
python3 scripts/check-oidc-jwks.py /path/to/public-jwks.json
python3 -m py_compile scripts/check-oidc-jwks.py
```

Not run here: updating Kubernetes Secrets on a cluster, kubelet projection
timing, IdP key creation/switchover, real OIDC sign-in after rotation, real
PostgreSQL/S3/KMS rotations, and rollback on staging. Record that evidence in
`docs/production-operator-handoff.md` and `docs/release-checklist.md` before
claiming these rotations are verified.
