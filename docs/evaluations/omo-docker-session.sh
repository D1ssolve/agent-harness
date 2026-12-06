#!/bin/bash
# Manual reproducible smoke: public installation, then a fixture on isolated loopback.
set -euo pipefail
umask 077
context="${1:?specify a local Docker context, e.g. desktop-linux}"
docker_local() { env -u DOCKER_HOST -u DOCKER_CONTEXT docker --context "$context" "$@"; }
endpoint="$(docker_local context inspect "$context" --format '{{.Endpoints.docker.Host}}')"
[[ "$endpoint" == unix:///* ]] || { printf '%s\n' "A local Unix Docker endpoint is required." >&2; exit 2; }
dir="$(mktemp -d "${TMPDIR:-/tmp}/harness-omo-session.XXXXXXXX")"
dir="$(cd "$dir" && pwd -P)"
source_dir="$(cd "$(dirname "$0")" && pwd -P)"
# Verified arm64 image. Neither the user's OmO config nor a real checkout is mounted.
image="node@sha256:f3690d9da7fcdea20facb2f14f08cbd0f6e442164d8b4bae44f11e850597b48f"
fetched=0
cleanup() {
  if [[ "$fetched" == 1 ]]; then
    docker_local image rm "$image" >/dev/null 2>&1 || printf '%s\n' "Temporary Node image still referenced; not forced." >&2
  fi
  rm -rf -- "$dir"
}
trap cleanup EXIT
mkdir "$dir/npm" "$dir/state" "$dir/work"
if ! docker_local image inspect "$image" >/dev/null 2>&1; then
  docker_local pull --platform linux/arm64 "$image"
  fetched=1
fi
docker_local run --rm --pull=never --user "$(id -u):$(id -g)" -e HOME=/tmp -e npm_config_cache=/tmp/npm-cache \
  --mount "type=bind,source=$dir/npm,target=/stage" --workdir /stage "$image" \
  npm install --registry=https://registry.npmjs.org --ignore-scripts --no-fund --no-audit --save-exact omo-ai@5.1.99
printf '1\n' > "$dir/work/value.txt"
chmod 0777 "$dir/work" "$dir/state"
chmod 0666 "$dir/work/value.txt"
# Mode bits apply only under our new, private temporary directory, for image UID 1000.
session="$("/usr/bin/uuidgen" | tr '[:upper:]' '[:lower:]')"
for phase in create resume; do
  docker_local run --rm --pull=never --network=none --read-only --cap-drop=ALL \
   --security-opt=no-new-privileges:true --pids-limit=80 --memory=1536m --cpus=2 \
   --user 1000:1000 --tmpfs /tmp:rw,nosuid,nodev,size=32m --workdir /work \
   --mount "type=bind,source=$dir/npm,target=/stage,readonly" \
   --mount "type=bind,source=$source_dir/omo-docker-session.mjs,target=/proof/probe.mjs,readonly" \
   --mount "type=bind,source=$dir/state,target=/state" \
   --mount "type=bind,source=$dir/work,target=/work" \
   "$image" node /proof/probe.mjs "$phase" "$session"
done
test "$(cat "$dir/work/value.txt")" = 2
