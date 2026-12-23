# Exporting everything

`manage.py export_all_data` writes all of Juristid's content to one folder that can be read, searched and loaded
elsewhere without Juristid. The decisions behind it are in [ADR 0268](adr/0268-everything-can-leave-in-one-folder-that-works-without-juristid.md).

It is not a backup. A backup restores Juristid ([RECOVERY.md](../deploy/unraid-main/RECOVERY.md)); an export is for
leaving it, or for building something else on the same content.

## What comes out

```
juristid-eksport-2026-12-23-1130/
  LOEMIND.txt        what is where, and the result of the check
  index.html         every Teema; open it in a browser
  teemad.csv         the same list for Excel
  failid.csv         every file: where it is, whose it is, size, SHA-256
  puudu.csv          files that could not be included, with the reason
  kontroll.json      the export compared with the database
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

Left out on purpose, each with its row count in `kontroll.json`: passwords, codes, tokens, sessions and the security
log; people's private notes and settings; the search index and everything else that is computed from what is here;
the application's own bookkeeping. `app/data_export/catalogue.py` is the list.

## Before

* **The folder is as confidential as Juristid.** Restricted Teemad are in it. Choose where it goes, who may read
  that place and when it is deleted before making it.
* The person named in `--by` must be an active account that administers accounts. Making an export leaves rows in the
  security log: who, when, why, how many.
* Not during a release or the nightly cycle. The export reads one moment of the database, so a migration would wait
  for it to end.
* Never export into a backup folder.

## Making one on the server

A container of its own, beside the live one: it has its own memory ceiling (that of `web`), so running out stops the
export and not the register. The output folder belongs to the application's user, 10001.

```bash
OUT=<an empty folder on a disk with room>
install -d -m 0700 -o 10001 -g 10001 "$OUT"
docker compose -p juristid-main -f <compose.yml> run --rm --no-deps -v "$OUT":/eksport web \
  nice -n 19 python manage.py export_all_data --out /eksport \
  --by <administrator's address> --reason "<why>"
```

`JURISTID_IMAGE_TAG` and the other compose variables must be those of the running release
([OPERATOR.md](../deploy/unraid-main/OPERATOR.md)).

The command checks the free space first and again as it goes, and stops rather than leave less than `--reserve-gb`
(20) free.

## Reading the result

It ends with `Complete.`, or with exit code 1 and what differs. The check counts what is in the finished folder and
compares it with the database: Teemad, every kind of record on a Teema, every row of every table, every file, and
every file's content by reading it back.

* A folder still called `….pooleli` was not finished. Delete it and start again.
* `puudu.csv`, `juristidi_oma` = `jah`: Juristid should have this file and does not have it intact. The export is
  not complete; go to RECOVERY.md Scenario C.
* `juristidi_oma` = `ei`: a file named on an old OneNote page whose content was never taken over. It is listed
  and does not make the export incomplete.
