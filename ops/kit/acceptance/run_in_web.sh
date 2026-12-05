#!/bin/bash
# r105 acceptance runner (KIT-02 + KIT-03) — streams a staged, READ-ONLY acceptance script into the RUNNING web container on
# stdin: nothing is copied into the container (the staged files stay 0600 root; the app user never needs to read them).
# persona_prelude.py is prepended: the reader personas are resolved from the database inside the container, and the
# placeholder lines HEAD_NAME / LAWYER_NAMES / LAWYER_NAME / AIPRICE_EXPECTED are replaced before the script runs (the
# names exist only in the container's memory and in the 0600 log on this host).
#   bash $REL/acceptance108/run_in_web.sh <script.py> > $REL/acceptance/<name>.log 2>&1
# The web container has NO Lovable credentials (never give it any); scripts that read Lovable use the one-off container
# (b_fresh_sample.sh, b_full_verification.sh).
set -euo pipefail
# kit-next (TQ-E, OPS-14): every script streamed here runs in a session that STARTS read-only (the same PGOPTIONS the
# read-only shim gives e_r108_checks.sh and the night check). r108's operator order ran smoke/acceptance/status through this
# runner from a plain shell, i.e. read-write; their read-only property rested on each script's own discipline.
# The prelude below proves it before the script runs: a write through Django's connection must be refused.
HERE="$(cd "$(dirname "$0")" && pwd)"
REL="${REL:-$(dirname "$HERE")}"
arg="${1:-}"
script=""
for c in "$arg" "$HERE/$arg" "$REL/$arg"; do
  if [ -n "$arg" ] && [ -f "$c" ]; then script="$c"; break; fi
done
[ -n "$script" ] || { echo "STOP: no such script [$arg] (give a path, a name in acceptance108/ or a name in the release dir)"; exit 2; }
aip="$(cat "$REL/d1.baseline/aiprice-count.txt" 2> /dev/null || cat "$REL/d1/aiprice-count.txt" 2> /dev/null || true)"
[[ "$aip" =~ ^[0-9]+$ ]] || aip=None
# ops/kit (requirement: read-only by privilege, not by session setting). With KIT_VERIFY_ENV_FILE — a 0600 file on the host with
# POSTGRES_USER=<verifier role> and POSTGRES_PASSWORD=… — the streamed program first switches every Django connection to that
# role (created with `manage.py mcp_db_role --apply --role <name> --password-stdin`: SELECT-only, no sequence, owns nothing), so
# a write is refused by PRIVILEGE even if a script switches the session default off, opens SET TRANSACTION READ WRITE or opens a
# new connection. The credentials travel on stdin only (never in argv or the container's environment). Without the file the
# session default alone applies, which a script can undo — README.md «Read-only, honestly».
verify_lines=(); vuser=""
if [ -n "${KIT_VERIFY_ENV_FILE:-}" ]; then
  [ -r "$KIT_VERIFY_ENV_FILE" ] || { echo "STOP: KIT_VERIFY_ENV_FILE $KIT_VERIFY_ENV_FILE unreadable"; exit 2; }
  [ "$(stat -c %a "$KIT_VERIFY_ENV_FILE")" = 600 ] || { echo "STOP: $KIT_VERIFY_ENV_FILE must be mode 600"; exit 2; }
  vuser="$(sed -n 's/^POSTGRES_USER=//p' "$KIT_VERIFY_ENV_FILE" | head -1)"
  vpass="$(sed -n 's/^POSTGRES_PASSWORD=//p' "$KIT_VERIFY_ENV_FILE" | head -1)"
  { [[ "$vuser" =~ ^[a-z_][a-z0-9_]{0,62}$ ]] && [ -n "$vpass" ]; } || { echo "STOP: $KIT_VERIFY_ENV_FILE needs POSTGRES_USER (a role name) and POSTGRES_PASSWORD"; exit 2; }
  vhex="$(printf '%s' "$vpass" | od -An -tx1 | tr -d ' \n')"
  verify_lines=("from django.db import connections as _v_cs"
    "for _v_a in _v_cs:"
    "    _v_cs[_v_a].close(); _v_cs[_v_a].settings_dict['USER'] = '$vuser'; _v_cs[_v_a].settings_dict['PASSWORD'] = bytes.fromhex('$vhex').decode()"
    "with _v_cs['default'].cursor() as _c:"
    "    _c.execute('select current_user, session_user')"
    "    if _c.fetchone() != ('$vuser', '$vuser'): raise SystemExit('STOP: not connected as the verifier role; nothing ran')"
    "print('connected as the verifier role $vuser (writes refused by privilege)')")
fi
echo "=== run_in_web $(basename "$script") $(date -u +%FT%TZ) (stdin-streamed; AIPRICE_EXPECTED=$aip${vuser:+; verifier role $vuser})"
{
  [ "${#verify_lines[@]}" = 0 ] || printf '%s\n' "${verify_lines[@]}"
  printf '%s\n' "from django.db import connection as _ro_c, transaction as _ro_t" \
    "try:" \
    "    with _ro_t.atomic(), _ro_c.cursor() as _c:" \
    "        _c.execute('update core_nightlysteprecord set rc = rc where false')" \
    "    raise SystemExit('STOP: this session is NOT read-only; nothing ran')" \
    "except Exception as _e:" \
    "    if 'read-only' not in str(_e) and 'permission denied' not in str(_e): raise" \
    "print('READ-ONLY session proven (a write was refused)')"
  cat "$HERE/persona_prelude.py"
  echo
  sed -E -e 's/^HEAD_NAME = .*$/HEAD_NAME = _R100_HEAD.display_name/' \
         -e 's/^LAWYER_NAMES = .*$/LAWYER_NAMES = [u.display_name for u in _R100_LAWYERS]/' \
         -e 's/^LAWYER_NAME = .*$/LAWYER_NAME = _R100_LAWYERS[0].display_name/' \
         -e "s/^AIPRICE_EXPECTED = .*\$/AIPRICE_EXPECTED = $aip/" "$script"
} | docker exec -i -e PGOPTIONS="-c default_transaction_read_only=on" juristid-main-web python manage.py shell -c "import sys; exec(compile(sys.stdin.read(), '$(basename "$script")', 'exec'))"
