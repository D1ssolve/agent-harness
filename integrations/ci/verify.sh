#!/bin/sh
# Run from a trusted checkout or image, never a PR's copy of this script.
set -eu
: "${AXIOS_BIN:?absolute path to trusted axios}" "${CHECKOUT:?}" "${OPERATOR_PROFILE:?}"
: "${BASE_SHA:?}" "${HEAD_SHA:?}" "${PRIVATE_DIR:?}"
case "$AXIOS_BIN" in /*) ;; *) exit 2 ;; esac
umask 077
run=$(mktemp -d "$PRIVATE_DIR/axios.XXXXXXXX")
printf 'Private evidence directory %s\n' "$run" >&2
"$AXIOS_BIN" verify --profile "$OPERATOR_PROFILE" --repo "$CHECKOUT" \
  --base "$BASE_SHA" --candidate "$HEAD_SHA" --output "$run/result" > "$run/decision.json"
"$AXIOS_BIN" audit --profile "$OPERATOR_PROFILE" --receipt "$run/result/receipt.json" \
  --base "$BASE_SHA" --candidate "$HEAD_SHA"
