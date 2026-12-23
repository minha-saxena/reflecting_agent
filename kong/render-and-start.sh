#!/bin/sh
# Render kong.yml.tmpl with secrets/limits from env, then start Kong.
set -eu

: "${RATE_LIMIT_QUERY_PER_MINUTE:=10}"
: "${RATE_LIMIT_QUERY_PER_HOUR:=200}"
: "${RATE_LIMIT_UI_QUERY_PER_MINUTE:=60}"
: "${RATE_LIMIT_API_PER_MINUTE:=120}"

for name in KONG_UI_API_KEY KONG_CLIENT_API_KEY; do
  eval "value=\${$name:-}"
  case "$value" in
    "") echo "render-and-start: $name is required" >&2; exit 1 ;;
    *[!A-Za-z0-9_-]*) echo "render-and-start: $name may only contain letters, digits, '-' and '_'" >&2; exit 1 ;;
  esac
done

sed \
  -e "s|\${KONG_UI_API_KEY}|${KONG_UI_API_KEY}|g" \
  -e "s|\${KONG_CLIENT_API_KEY}|${KONG_CLIENT_API_KEY}|g" \
  -e "s|\${RATE_LIMIT_QUERY_PER_MINUTE}|${RATE_LIMIT_QUERY_PER_MINUTE}|g" \
  -e "s|\${RATE_LIMIT_QUERY_PER_HOUR}|${RATE_LIMIT_QUERY_PER_HOUR}|g" \
  -e "s|\${RATE_LIMIT_UI_QUERY_PER_MINUTE}|${RATE_LIMIT_UI_QUERY_PER_MINUTE}|g" \
  -e "s|\${RATE_LIMIT_API_PER_MINUTE}|${RATE_LIMIT_API_PER_MINUTE}|g" \
  /kong/kong.yml.tmpl > /tmp/kong.yml

exec /docker-entrypoint.sh kong docker-start
