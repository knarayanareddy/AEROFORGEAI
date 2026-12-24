#!/bin/sh
# Render the same-origin nginx server block, validate nginx configuration, and
# start the unprivileged web container. Fails closed on unsafe upstream values.
set -eu

fail() {
    printf 'aeroforge-entrypoint: %s\n' "$*" >&2
    exit 1
}

reject_unsafe_value() {
    value=$1
    label=$2
    case "$value" in
        *" "*|*";"*|*"{"*|*"}"*|*'"'*|*"'"*|*'$'*|*'\'*|*'#'*|*'?'*|*'@'*)
            fail "$label contains unsafe characters"
            ;;
    esac
    case "$value" in
        *REPLACE_WITH*|*example.invalid*|*PLACEHOLDER*)
            fail "$label still contains a placeholder value"
            ;;
    esac
}

AEROFORGE_PUBLIC_ORIGIN=${AEROFORGE_PUBLIC_ORIGIN:-}
AEROFORGE_API_UPSTREAM=${AEROFORGE_API_UPSTREAM:-http://aeroforge-api:8000}
AEROFORGE_OIDC_UPSTREAM=${AEROFORGE_OIDC_UPSTREAM:-}

case "$AEROFORGE_PUBLIC_ORIGIN" in
    https://?*) ;;
    *) fail "AEROFORGE_PUBLIC_ORIGIN must be an https:// origin" ;;
esac
case "$AEROFORGE_PUBLIC_ORIGIN" in
    https://*/*) fail "AEROFORGE_PUBLIC_ORIGIN must not contain a path" ;;
esac
reject_unsafe_value "$AEROFORGE_PUBLIC_ORIGIN" "AEROFORGE_PUBLIC_ORIGIN"

AEROFORGE_API_UPSTREAM=${AEROFORGE_API_UPSTREAM%/}
case "$AEROFORGE_API_UPSTREAM" in
    http://?*|https://?*) ;;
    *) fail "AEROFORGE_API_UPSTREAM must be an http:// or https:// upstream" ;;
esac
case "$AEROFORGE_API_UPSTREAM" in
    http://*/*|https://*/*) fail "AEROFORGE_API_UPSTREAM must not contain a path" ;;
esac
reject_unsafe_value "$AEROFORGE_API_UPSTREAM" "AEROFORGE_API_UPSTREAM"

case "$AEROFORGE_OIDC_UPSTREAM" in
    https://?*) ;;
    *) fail "AEROFORGE_OIDC_UPSTREAM must be an https:// upstream" ;;
esac
AEROFORGE_OIDC_UPSTREAM=${AEROFORGE_OIDC_UPSTREAM%/}
case "$AEROFORGE_OIDC_UPSTREAM" in
    https://*/*) fail "AEROFORGE_OIDC_UPSTREAM must not contain a path" ;;
esac
reject_unsafe_value "$AEROFORGE_OIDC_UPSTREAM" "AEROFORGE_OIDC_UPSTREAM"

export AEROFORGE_PUBLIC_ORIGIN AEROFORGE_API_UPSTREAM AEROFORGE_OIDC_UPSTREAM

mkdir -p /tmp/aeroforge-nginx \
    /tmp/nginx-client-body \
    /tmp/nginx-proxy \
    /tmp/nginx-fastcgi \
    /tmp/nginx-uwsgi \
    /tmp/nginx-scgi

envsubst '${AEROFORGE_API_UPSTREAM} ${AEROFORGE_OIDC_UPSTREAM}' \
    < /etc/nginx/aeroforge/server.conf.template \
    > /tmp/aeroforge-nginx/aeroforge.conf

# Validate before serving so a malformed upstream or header include stops the
# container instead of serving a half-configured site.
nginx -t -c /etc/nginx/nginx.conf

exec "$@"
