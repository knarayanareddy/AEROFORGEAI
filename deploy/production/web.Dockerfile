# Production web image: AeroForge single-file app, OpenCADStudio v2026.52 web
# build, same-origin /v1 + /health API proxy, and same-origin /oidc OIDC proxy.
#
# Both base images are pinned by required digest build arguments. A mutable tag
# or an empty/guessed digest fails the build closed. Resolve the approved
# digests from the target registry mirror:
#
#   docker build \
#     --build-arg NODE_BASE_DIGEST=sha256:<approved-node-digest> \
#     --build-arg NGINX_BASE_DIGEST=sha256:<approved-nginx-unprivileged-digest> \
#     -f deploy/production/web.Dockerfile \
#     -t registry.example/aeroforge/web:cad-studio-v2 .
#
# This Dockerfile has not been built in the sandbox because no container runtime
# or registry is available. See deploy/production/README.md.

ARG NODE_BASE_DIGEST
ARG NGINX_BASE_DIGEST

FROM node:22.12.0-alpine@${NODE_BASE_DIGEST} AS web-build

# unzip is required by scripts/fetch-opencadstudio-web.mjs. ca-certificates is
# installed in the build stage only as a harmless base dependency; the runtime
# stage installs its own CA bundle for OIDC upstream HTTPS verification.
RUN apk add --no-cache unzip ca-certificates

WORKDIR /src

# The production build writes to dist-production; the runtime stage copies it.
ENV AEROFORGE_OUT_DIR=dist-production

COPY package.json package-lock.json ./
RUN npm ci

# Only the inputs needed by the production build, pinned asset fetch, and
# asset verification are copied. The Dockerfile-specific .dockerignore also
# keeps the build context free of node_modules, dist, vendor, and local
# artifacts. The profile check reads only docs/adr-002-cad-studio-v2.md, and
# the OCS fetch copies the root THIRD-PARTY-NOTICES.md into the redistributed
# OpenCADStudio directory.
COPY tsconfig.json vite.config.ts index.html THIRD-PARTY-NOTICES.md ./
COPY docs/adr-002-cad-studio-v2.md ./docs/adr-002-cad-studio-v2.md
COPY src ./src
COPY public ./public
COPY config ./config
COPY scripts ./scripts
COPY third_party ./third_party
COPY deploy/production/render-nginx-security-headers.mjs /usr/local/bin/render-nginx-security-headers.mjs

RUN mkdir -p build \
 && npm run build:production \
 && npm run fetch:opencadstudio-web \
 && npm run verify:production-assets \
 && node /usr/local/bin/render-nginx-security-headers.mjs \
      dist-production/_headers build/aeroforge-security-headers.conf \
 && test -f dist-production/index.html \
 && test -f dist-production/vendor/cadam/openscad.wasm \
 && test -f vendor/opencadstudio-web/VERSION.json \
 && test -f vendor/opencadstudio-web/LICENSE \
 && test -f vendor/opencadstudio-web/SOURCE-OFFER.txt \
 && test -f vendor/opencadstudio-web/THIRD-PARTY-NOTICES.md

FROM nginxinc/nginx-unprivileged:1.27-alpine@${NGINX_BASE_DIGEST} AS runtime

LABEL org.opencontainers.image.title="aeroforge-web" \
      org.opencontainers.image.source="https://github.com/knarayanareddy/AEROFORGEAI" \
      org.opencontainers.image.description="AeroForge cad-studio-v2 production web image with same-origin API/OIDC proxy and pinned OpenCADStudio web build"

# gettext provides envsubst for the runtime upstream template; ca-certificates
# verifies the HTTPS OIDC upstream. The final image runs as the unprivileged
# nginx user (UID/GID 101) with a read-only root filesystem in Kubernetes.
USER root
RUN apk add --no-cache gettext ca-certificates \
 && mkdir -p /etc/nginx/aeroforge /etc/nginx/snippets /usr/share/nginx/opencadstudio /usr/share/nginx/html /etc/aeroforge

COPY deploy/production/nginx.conf /etc/nginx/nginx.conf
COPY deploy/production/nginx-server.conf.template /etc/nginx/aeroforge/server.conf.template
COPY deploy/production/entrypoint.sh /usr/local/bin/aeroforge-entrypoint.sh
RUN chmod 0755 /usr/local/bin/aeroforge-entrypoint.sh

COPY --from=web-build /src/dist-production /usr/share/nginx/html
COPY --from=web-build /src/vendor/opencadstudio-web /usr/share/nginx/opencadstudio
COPY --from=web-build /src/build/aeroforge-security-headers.conf /etc/nginx/snippets/aeroforge-security-headers.conf

# No config file is baked into /etc/aeroforge/job-service-config.json. Missing
# runtime config makes the frontend fail closed; operators mount the reviewed
# ConfigMap or read-only file. The OpenCADStudio LICENSE and notices are part of
# /usr/share/nginx/opencadstudio from the verified upstream release.

USER 101:101
EXPOSE 8080

ENTRYPOINT ["/usr/local/bin/aeroforge-entrypoint.sh"]
CMD ["nginx", "-g", "daemon off;"]
