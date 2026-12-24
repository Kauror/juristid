#!/usr/bin/env bash
# What ssh-keygen asks for the publishing key's passphrase (juristid-publish.sh). The passphrase
# is in a file in memory, so it is never on a command line.
set -euo pipefail
exec cat -- "$JURISTID_PASSPHRASE_FILE"
