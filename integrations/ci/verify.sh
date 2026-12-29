#!/bin/sh
# Run from a trusted checkout or image, never a PR's copy of this script.
set -eu
: "${AXIOM_BIN:?absolute path to trusted axiom}" "${CHECKOUT:?}" "${OPERATOR_PROFILE:?}"
: "${BASE_SHA:?}" "${HEAD_SHA:?}" "${PRIVATE_DIR:?}"
case "$AXIOM_BIN" in /*) ;; *) exit 2 ;; esac
umask 077
run=$(mktemp -d "$PRIVATE_DIR/axiom.XXXXXXXX")
printf 'Private evidence directory %s\n' "$run" >&2
"$AXIOM_BIN" verify --profile "$OPERATOR_PROFILE" --repo "$CHECKOUT" \
  --base "$BASE_SHA" --candidate "$HEAD_SHA" --output "$run/result" > "$run/decision.json"
"$AXIOM_BIN" audit --profile "$OPERATOR_PROFILE" --receipt "$run/result/receipt.json" \
  --base "$BASE_SHA" --candidate "$HEAD_SHA"
