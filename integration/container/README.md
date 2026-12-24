# Immutable runner image

The runner Dockerfile is intentionally fail-closed for production builds:
`PYTHON_BASE_DIGEST` is a required build argument. Do not replace it with a
mutable tag or guess a digest.

## API, worker, and migration commands

The same immutable runner image contains the production API, durable worker,
migration runner, and solver environment. Start each process with its explicit
enable gate after the migration Job and deployment review are complete:

```sh
# One-shot migration Job. Export AEROFORGE_STORAGE_URL in the operator shell
# or inject it from the deployment secret; the value is not placed in argv.
docker run --rm --entrypoint python -e AEROFORGE_STORAGE_URL \
  "$IMAGE_REF" /opt/aeroforge/scripts/run-production-migrations.py

# API (requires AEROFORGE_ENABLE_PRODUCTION_API=true and all readiness checks)
docker run --rm --entrypoint python "$IMAGE_REF" -m aeroforge_integration.production_app

# Durable worker (requires AEROFORGE_ENABLE_WORKER=true and a Kubernetes
# service-account token plus the solver PVC/work-root settings)
docker run --rm --entrypoint python "$IMAGE_REF" -m aeroforge_integration.worker
```

The migrations are copied to `/opt/aeroforge/integration/migrations`. The
runner applies each pending file in order inside its own transaction, records
the filename and SHA-256 checksum in `schema_migrations`, refuses edited
historical migrations, and is idempotent on rerun. It never prints the DSN.
Never put credentials in command arguments; use the deployment Secret or
environment injection.

## Operator procedure

1. Resolve `python:3.11.11-slim-bookworm` through the approved registry mirror.
2. Build with the approved base digest:

   ```sh
   docker build \
     --build-arg PYTHON_BASE_DIGEST=sha256:<approved-base-digest> \
     -f integration/container/Dockerfile \
     -t registry.example/aeroforge/cad-mesh-runner:8.6.0
   ```

3. Push the image and resolve the immutable registry digest. A local image ID or
   timestamp tag is not sufficient.
4. Run `integration/container/capture-provenance.sh` with `IMAGE_REF` set to the
   pushed `repository@sha256:...` reference. Capture:
   - image and base identity;
   - `pip freeze` and OS package inventory;
   - an SPDX or CycloneDX SBOM;
   - vulnerability scan output;
   - CadQuery/Gmsh/SU2 preflight output;
   - the worker image digest and deployment configuration.
5. Obtain and independently verify a signed image provenance/attestation (for
   example with the organization-approved cosign/SLSA policy). The local
   `provenance.json` is a hash inventory, not a signature.
6. Copy the resolved values and retained attestation path into a reviewed
   deployment image lock based on `image-lock.example.json`. Never commit
   credentials or private registry tokens.
7. Run the worker rootless, with a read-only root filesystem, no network, dropped
   capabilities, a seccomp/AppArmor profile, explicit mounts, and bounded CPU,
   memory, process, disk, and wall time. Those are runtime controls and cannot
   be established by this Dockerfile alone.

The sandbox does not provide a container runtime or a registry, so the example
lock remains unresolved here. `scripts/check-container-lock.py` rejects it in a
release gate and reports exactly which operator fields are still missing.
