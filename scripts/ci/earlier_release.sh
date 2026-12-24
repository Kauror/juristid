#!/usr/bin/env bash
# Is this the document of an earlier release of ours? (docs/adr/0276)
#
#   earlier_release.sh TAG CLASS DOCUMENT SIGNATURE SIGNERS HISTORY
#
# Signed by a key SIGNERS lists, or named in HISTORY. When a key is taken out of SIGNERS, what it signed before is named
# there, one line for each document: "<tag> <class> <SHA-256>", then a reason. The key itself is believed nowhere again,
# so whoever has it can add nothing to the history.
set -euo pipefail
tag="$1" class="$2" document="$3" signature="$4" signers="$5" history="$6"
if ssh-keygen -Y verify -f "$signers" -I "juristid-release-$class" -n "juristid-release-$class" \
  -s "$signature" <"$document" >/dev/null 2>&1; then
  exit 0
fi
sha="$(sha256sum <"$document" | cut -d' ' -f1)"
named="$(awk -v tag="$tag" -v class="$class" -v sha="$sha" '$1 == tag && $2 == class && $3 == sha' "$history")"
[ -n "$named" ] || { echo "$tag: the $class document ($sha) has no signature of ours and the history does not name it" >&2; exit 1; }
