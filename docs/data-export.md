# Exporting everything

`manage.py export_all_data` writes all of Juristid's content to one folder that can be read, searched and loaded
elsewhere without Juristid. The decisions behind it are in [ADR 0268](adr/0268-everything-can-leave-in-one-folder-that-works-without-juristid.md).

It is not a backup. A backup restores Juristid ([RECOVERY.md](../deploy/unraid-main/RECOVERY.md)); an export is for
leaving it, or for building something else on the same content.

## What comes out

```
juristid-eksport-2026-12-23-1130/
  LOEMIND.txt        what is where, and the result of the check
  Juristid.xlsx      every Teema, every file, and what has no Teema, with links that open the page or the file
  index.html         every Teema; open it in a browser
  teemad.csv         the same list for Excel
  failid.csv         every file: where it is, whose it is, size, SHA-256
  puudu.csv          files that could not be included, with the reason
  kontroll.json      the export compared with the database
  VORMING.txt        how the data is built, for somebody loading it into another system
  kontrollsummad.txt SHA-256 of every file above and below
  teemad/2026/2026_14 Pealkiri/
    teema.html       the Teema as a page
    teema.json       the same and the rest of it, for a program
    failid/          its files under their own names
      eemaldatud/  varasemad versioonid/  onenote/
  teemata/           letters, OneNote pages and archive files that belong to no Teema
  andmed/            every table, one JSON object per line; kirjeldus.json explains the columns
```

* A file name keeps what it was, except characters Windows refuses. A second file of the same name gets « (2)».
* `teema.json` puts a readable `<column>_nimi` beside every id.
* `failid.csv` is the map for a program: its `kirje` and `kirje_id` lead to the row in `andmed/`.

### As downloads

With `--zip-mb` (the host script asks for 1000) the folder is handed over as ZIP files instead: `ulevaade` (lists and
tables), `teemad-<years>` and `teemata`. Small years share a file, a large year has several, and a Teema is never split.
Beside them are their checksums and `KUIDAS.txt`, which says how to put them together: unpack every one into the same
folder. Paths are kept to 180 characters so that Windows' own unpacking takes them. Every part is read back before the
unpacked folder is removed.

Left out on purpose, each with its row count in `kontroll.json`: passwords, codes, tokens, sessions and the security
log; people's private notes and settings; the search index and everything else that is computed from what is here;
the application's own bookkeeping. `app/data_export/catalogue.py` is the list.

A permanently deleted Teema is not in it either: no folder, no line in the lists. The tables keep the rows other rows
point at, without their text, so that they can be loaded.

## Before

* **The folder is as confidential as Juristid.** Restricted Teemad are in it. Choose where it goes, who may read
  that place and when it is deleted before making it.
* The person named in `--by` must be an active account that administers accounts. Making an export leaves rows in the
  security log: who, when, why, how many.
* **Never during a release, the nightly backup, the nightly cycle or the Lovable sync.** The export holds one snapshot
  of the database open for as long as it runs. A migration would wait behind it, and every page behind the migration.
  The script below refuses while any of them runs, holds their locks while it runs itself, and starts only between
  8:00 and 19:59 Tallinn time with a limit of two hours, so it has ended before the night's first job. Do not start
  the management command on the server by hand: it cannot see those locks from inside a container.

## Making one in Haldus

Haldus → Andmed → Eksport, for a signed-in administrator who administers accounts. Write the reason and press «Koosta
eksport». The server starts it within 20 minutes, at 8:09 the earliest and 19:49 the latest; asked for later, it starts at 8:09. The page
then lists the ZIP files. Starting and downloading ask for the password and the phone code when the last proof is older
than ten minutes. The files are deleted after seven days, or at once with «Kustuta».

Once a Teema in an export is deleted for good, or a file in it is locked by the virus check, that export is not handed
out any more and reads «Vananenud». Make a new one.

What it needs on the server:

* The folder `/mnt/user/tmp/juristid-haldus/juristid-eksport`, mounted into `web` by compose (`JURISTID_EXPORT_ROOT`
  moves it). It must not be in a share a nightly copy takes (below). The first firing of the job gives it its owner and mode.
* `deploy/unraid-main/cron/juristid-export.cron`, installed as `/boot/config/plugins/dynamix/juristid-export.cron`, then
  `update_cron`. Without it nothing starts and nothing is deleted, and `production_status` says so after a day.
* At most three files are downloaded at once, whoever downloads them, because each keeps a thread of the web server. A
  fourth is sent back to the page to wait. A broken download frees its place by itself.
* If the whole server restarts while an export is made, the page says «Koostamisel» until two and a half hours after the
  start. Then the job marks it failed and deletes what was made, and a new one can be asked for. Nothing starts again by
  itself.
* What the job says: `grep juristid-export /var/log/syslog`.

The job deletes every `juristid-eksport-*` folder there that is not a finished export on the page. An export made with
the command below goes to the same place when `--out` is `/mnt/user/tmp/juristid-haldus`, so give that one another
folder.

## Making one on the server

```bash
OUT=/mnt/user/tmp/juristid-eksport-kasitsi
mkdir -p "$OUT"
scripts/deploy/juristid-export.sh \
  --compose-file deploy/unraid-main/compose.yml \
  --data-root /mnt/user/appdata/juristid-main \
  --backup-root /mnt/user/backups/juristid-main \
  --out "$OUT" --by <administrator's address> --reason "<why>"
```

* **Where it goes.** `/mnt/user/tmp/juristid-eksport-kasitsi/juristid-eksport/`, readable by the application's user and root
  only. No nightly copy takes the `tmp` share. The script refuses a folder under appdata, the backup root or the
  `juristid-main` share, because the host's USB backup copies those and an export would stay in its old copies after it
  is deleted here. For any other folder, look at that backup's list of shares first.
* **Memory.** The export runs in a container of its own (`juristid-data-export`) from the image the live `web` runs,
  with a ceiling of 2 GB (`--memory`) and no swap. Running out ends the export, not the register.
* **Space.** The command adds up what it may write at most before it starts, and looks again before every file, page
  and table. ZIP files need twice as much while they are made. It stops rather than leave less than `--reserve-gb` (20) free.
* **A release meanwhile** is refused by its own preflight until the export ends. To make room for one, stop the export
  with Ctrl+C: the script removes its container and gives the locks back.
* If the script itself was killed, its container may still be reading: `docker rm -f juristid-data-export`. The host
  lock it left is taken over by the next backup or sync once it is half an hour old.

## Reading the result

It ends with `Complete.`, or with exit code 1 and what differs. The check counts what is in the finished folder and
compares it with the database: Teemad, every kind of record on a Teema, every row of every table, every file, and
every file's content by reading it back.

* A folder still called `….pooleli` was not finished. There can be two, the folder and its ZIP files, and both are as
  confidential as a finished export. The command and the host script name them. Delete them and start again.
* `puudu.csv`, `markus` = `lukus viirusekontrolli järel`: the virus check found something in this file and no
  administrator has opened it. It is left out on purpose and does not make the export incomplete. Open it in Haldus →
  Viirusekontroll if it is a false alarm, and export again.
* `puudu.csv`, any other reason with `juristidi_oma` = `jah`: Juristid should have this file and does not have it intact. The export is
  not complete; go to RECOVERY.md Scenario C.
* `juristidi_oma` = `ei`: a file named on an old OneNote page whose content was never taken over. It is listed
  and does not make the export incomplete.

## Building Juristid up again from an export

```bash
manage.py migrate                                # an empty database, the export's own revision
manage.py load_export --from <the unpacked «juristid» folder>
manage.py rebuild_search_index
manage.py rebuild_document_derivatives --all     # the text read out of the files, from the files
```

`andmed/versioon.json` names the revision whose tables these are. Load with that one, and migrate afterwards.

The command first checks that every part was unpacked and nothing has changed since. It refuses a database that holds a
Teema, a file or an account, so it cannot be aimed at a register in use. Everything goes in within one transaction,
every key between rows is checked, and then every table is compared with the export line by line and every file by its
checksum.

People come back as names: switched off, without a password, and with a made-up address, whatever they were. That
matters where people share one password and pick who they are, because an active account could be picked there. Their
role does come back. Make an administrator the way a new installation does, then give each person who is to work there
their real address and switch the account on in Haldus → Kasutajad. The comparison expects this one difference.

What `app/data_export/catalogue.py` leaves out (private notes, settings, the security log) is not there.

`tests/test_data_export_parts.py` does the whole round on invented data at every change.
