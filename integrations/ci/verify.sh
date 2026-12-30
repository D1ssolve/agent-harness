#!/bin/sh
# Run from a trusted checkout or image, never a PR's copy of this script.
set -eu
: "${COMMITVERDICT_BIN:?absolute path to trusted commitverdict}" "${CHECKOUT:?}" "${OPERATOR_PROFILE:?}"
: "${BASE_SHA:?}" "${HEAD_SHA:?}" "${PRIVATE_DIR:?}"
case "$COMMITVERDICT_BIN" in /*) ;; *) exit 2 ;; esac
umask 077
run=$(mktemp -d "$PRIVATE_DIR/commitverdict.XXXXXXXX")
printf 'Private evidence directory %s\n' "$run" >&2
"$COMMITVERDICT_BIN" verify --profile "$OPERATOR_PROFILE" --repo "$CHECKOUT" \
  --base "$BASE_SHA" --candidate "$HEAD_SHA" --output "$run/result" > "$run/decision.json"
"$COMMITVERDICT_BIN" audit --profile "$OPERATOR_PROFILE" --receipt "$run/result/receipt.json" \
  --base "$BASE_SHA" --candidate "$HEAD_SHA"
