#!/usr/bin/env bash
# Make the test server's publishing files, once, in a terminal on that server (docs/adr/0277).
#
#   juristid-publishing-keys.sh DIRECTORY
#
# DIRECTORY is root's, outside the data root and every backup, and survives a restart. Made there, mode 600:
#
#   publishing-key   signs what is published. ssh-keygen asks for its passphrase; it is typed again in the app
#                    for every publication, and is written nowhere
#   sealing-key.pem  opens the passphrase on its way from the app. If it is lost, delete it and run this again
#   github-token     pasted here, not shown: this repository only, "Actions: read and write" and nothing else
#
# What exists is left alone. Printed: the public half, for deploy/release-signers, and its fingerprint.
set -euo pipefail
umask 077

[ "$#" = 1 ] || { sed -n '4p' "$0" >&2; exit 64; }
DIR="$1"
stop() { echo "STOPPED: $*" >&2; exit 1; }
[ -d "$DIR" ] && [ -O "$DIR" ] || stop "$DIR is not a folder of yours"
chmod 700 "$DIR"
[ "$(stat -c %a "$DIR")" = 700 ] || stop "$DIR cannot be closed to others; choose a folder on another disk"

KEY="$DIR/publishing-key"
if [ ! -e "$KEY" ]; then
  echo "The publishing key. Type its passphrase twice: at least six words. Nothing shows while you type."
  ssh-keygen -q -t ed25519 -a 200 -C juristid-publish-live -f "$KEY" || stop "no key was made"
fi
if ssh-keygen -y -P '' -f "$KEY" >/dev/null 2>&1 </dev/null; then
  rm -f -- "$KEY" "$KEY.pub"
  stop "the publishing key needs a passphrase"
fi

SEALING="$DIR/sealing-key.pem"
if [ ! -e "$SEALING" ]; then
  openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out "$SEALING.new" 2>/dev/null || stop "no sealing key was made"
  mv "$SEALING.new" "$SEALING"
fi

TOKEN="$DIR/github-token"
if [ ! -e "$TOKEN" ]; then
  read -rsp "Paste the GitHub token and press Enter. Nothing shows: " token || stop "no token was given"
  echo
  [[ "$token" =~ ^[A-Za-z0-9_]{20,255}$ ]] || stop "that is not a GitHub token"
  printf '%s\n' "$token" >"$TOKEN"
  unset token
fi
chmod 600 "$KEY" "$SEALING" "$TOKEN"

read -r kind value _ <"$KEY.pub"
echo
echo "For deploy/release-signers (not secret):"
echo "juristid-publish-live namespaces=\"juristid-publish-live\" $kind $value juristid-publish-live"
echo "Its fingerprint, for your paper:"
ssh-keygen -lf "$KEY.pub"
