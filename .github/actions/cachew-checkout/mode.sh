#!/usr/bin/env bash
# SPDX-FileCopyrightText: © 2026 Tenstorrent USA, Inc.
# SPDX-License-Identifier: Apache-2.0
#
# Reads the cachew setting for action.yml's "mode" step and writes cachew=false|true|auto
# to $GITHUB_OUTPUT. It lives in a file so the runner does not echo it into every job log.
#
# The input and CACHEW_CHECKOUT are trimmed and lowercased as actions/checkout reads its
# inputs: `cachew: "false\n"` opts out like `false`.
set -eo pipefail

# The whitespace JavaScript's trim strips, matched byte by byte: [:space:]
# depends on the locale and never covers U+00A0 or U+FEFF, so a padded
# `false` would not opt out and the token would go to the cache.
LC_ALL=C
shopt -s extglob
space=$'[ \t\n\v\f\r]|\xc2\xa0|\xe1\x9a\x80|\xe2\x80[\x80-\x8a\xa8\xa9\xaf]|\xe2\x81\x9f|\xe3\x80\x80|\xef\xbb\xbf'
normalize() { local v="$1"; v="${v##*($space)}"; v="${v%%*($space)}"; printf '%s' "${v,,}"; }
mode="$(normalize "$CACHEW_INPUT")"
[ "$(normalize "${CACHEW_CHECKOUT:-}")" = false ] && mode=false
case "$mode" in false | true) ;; *) mode=auto ;; esac
echo "cachew=$mode" >>"$GITHUB_OUTPUT"
