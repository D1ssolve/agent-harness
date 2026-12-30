#!/bin/sh
# A board's trusted runner, not incoming code, must own the revision resolver.
# This only returns a verdict for an observed revision; it never promotes code.
set -eu
: "${CURRENT_REVISIONS_BIN:?absolute path to trusted resolver}" "${BASE_SHA:?}" "${HEAD_SHA:?}"
case "$CURRENT_REVISIONS_BIN" in /*) ;; *) exit 2 ;; esac
case "$BASE_SHA" in *[!0-9a-f]*) exit 2 ;; esac
case "$HEAD_SHA" in *[!0-9a-f]*) exit 2 ;; esac
case "${#BASE_SHA}:${#HEAD_SHA}" in 40:40|64:64) ;; *) exit 2 ;; esac

check_current() {
    if ! current=$("$CURRENT_REVISIONS_BIN"); then
        printf 'Current revisions unavailable; promotion eligibility blocked.\n' >&2
        return 3
    fi
    if [ "$current" != "$BASE_SHA $HEAD_SHA" ]; then
        printf 'Current revisions differ from the requested pair; reverify before promotion.\n' >&2
        return 3
    fi
}

check_current
# Do not expose successful audit output until the post-verification observation matches.
result=$(sh "$(dirname "$0")/verify.sh")
check_current
printf '%s\n' "$result"
