# CI-only migration test image for the disposable Kubernetes smoke test.
#
# This is NOT the production runner image and must never be published as one.
# It contains only the migration runner, the integration migrations module, the
# reviewed SQL migrations, and psycopg. It exists so the production
# migration-job.yaml can be exercised in kind without building the large
# CadQuery/Gmsh/SU2 runner image on every pull request.
#
# Build with an immutable Python base digest:
#   docker build \
#     --build-arg PYTHON_BASE_DIGEST=sha256:<verified-python-3.11.11-slim-bookworm-digest> \
#     -f deploy/k8s/ci/migrate.Dockerfile .
ARG PYTHON_BASE_DIGEST
FROM python:3.11.11-slim-bookworm@${PYTHON_BASE_DIGEST}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONNOUSERSITE=1 \
    PYTHONPATH=/opt/aeroforge \
    HOME=/tmp

RUN groupadd --gid 10001 aeroforge \
 && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin aeroforge \
 && python -m pip install --no-cache-dir --disable-pip-version-check 'psycopg[binary]==3.2.10'

COPY integration/aeroforge_integration /opt/aeroforge/aeroforge_integration
COPY integration/migrations /opt/aeroforge/integration/migrations
COPY scripts/run-production-migrations.py /opt/aeroforge/scripts/run-production-migrations.py
RUN chmod 0755 /opt/aeroforge/scripts/run-production-migrations.py

USER 10001:10001
WORKDIR /tmp
ENTRYPOINT ["python"]
CMD ["/opt/aeroforge/scripts/run-production-migrations.py"]
