# 0268 — Everything can leave, in one folder that works without Juristid

Date: 2026-12-23 · Status: **Proposed** (owner, 23.12.2026: «A way to export to all the data in some sort of organized
way. So it has all the text in a topic and then the files of the topic organized and usable in a way that if we want to
one day build something else or move somewhere, we don't have to go back and forth like we do now»). Points 1–9 need no migration.

## Context

Juristid could export what a page showed (CSV, Excel) and could be backed up as a database dump and a store of files
named by key. Neither answers «give me this Teema, whole»: the first has no files, the second needs Juristid to read.

## Decision

1. **One command, `export_all_data`, one folder.** A folder per Teema with a page, the same as JSON, and its files
   under their own names; lists on top; what belongs to no Teema in a place of its own; and every table as JSON
   Lines, so a relation nobody thought to show on the page is still there.
2. **Plain formats only**: HTML with no script, JSON, CSV, and the files as they came.
3. **Every table is decided by name.** `app/data_export/catalogue.py` lists what leaves and, with a reason, what stays:
   access and sign-in data, private notes and settings, what can be computed again, the application's own bookkeeping.
   A new table is in neither list: it stays inside, a test fails, and an export says it is incomplete, until somebody
   has read its columns and placed it. Accounts leave through a list of allowed columns.
4. **It proves itself.** After writing, the folder is read back and compared with `COUNT(*)` in the same database
   snapshot, and every file is hashed against its recorded SHA-256. Anything Juristid holds and the folder does not
   makes the export incomplete and the command fail. Files removed from a Teema are exported too, marked as removed.
5. **An account administrator, by name, with a reason.** Restricted content is included; the security log keeps who,
   when, why, how many, and refused attempts.
6. **It must not hurt the live server.** Tables are read in pieces, files a megabyte at a time; free space is checked
   before and throughout. `scripts/deploy/juristid-export.sh` runs it in a container of its own with its own memory
   ceiling, takes the cycle lock and the host lock (ADR 0229 §5) so that no release, backup, sync or nightly cycle
   overlaps it, and starts only in the daytime with a limit of two hours: a migration behind an open snapshot would
   hold up every page.
7. **A command on the server, no button** (replaced by 10). A download of several gigabytes of everything through the public address
   is a larger risk than the convenience is worth today. A button would need the owner's approval first.

8. **An Excel file on top, and ZIP files to download** (owner, 23.12.2026: «It could also be an Excel … with the links
   and everything … it needs several downloads, maybe in a zip … and everything organized in a way that it can be
   built up from that»). `Juristid.xlsx` lists every Teema, every file and what has no Teema, with relative links.
   ZIP and not RAR: every computer opens it. Parts are split by year with a size limit, never inside a Teema, and all
   unpack into one folder.
9. **It can be built up again, and that is tested.** `load_export` puts an export into an empty database and compares
   every row and every file with it. It refuses anything but an empty database. `VORMING.txt` in the export describes
   the data for a loader of some other system.
10. **A page, Haldus → Eksport** (owner, 23.12.2026, to the drawing: «Export in Haldus … that is good as well»). An
   administrator of accounts asks for an export with a reason and downloads the ZIP files there. **Additive migrations**
   `data_export/0001`, `audit/0049`.
   * **The page only writes the request down.** `juristid-export.sh --requested`, from cron every 20 minutes ([0285](0285-a-request-job-asks-the-database-before-it-starts-django.md)), makes it
     with the container, locks and hours of point 6. So no page waits, and a request made in the evening starts at 8.
     One request can be open at a time; the database refuses a second.
   * **Starting and every download ask for a proof of the person (password and phone code) no older than ten minutes**,
     like every change to an account. Every download leaves its own row in the security log, before the first byte.
   * **Three downloads at once**, over all web workers: each keeps one of the web server's twelve threads. The place is an
     operating system lock, so it frees itself when a download breaks off or a worker dies.
   * **Seven days, then gone.** The same job deletes them, and every folder no finished export owns, a half-made one
     included. «Kustuta» deletes at once. The files are in a share
     no nightly copy takes, so no copy outlives them. (The first drawing had them in the `juristid-main` share, which
     the host's USB backup does copy; the script now refuses it.)
   * `production_status` is red when a request has waited for a day or files outlive their days by one.
11. **A file the virus check holds stays inside** (ADR 0270). It is listed in `puudu.csv` with that reason, and the
   check counts it as explained only when the database says the same content is locked. The record and its text leave.

## Consequences

The same content may be written more than once: a file on two Teemad is in both folders, because a folder that points
elsewhere is not whole. An export costs about the size of the file store and somewhat over.

What has been downloaded, and a folder made with the command, is outside every control Juristid has. Who reads it and
when it is deleted is decided by the person who makes it ([docs/data-export.md](../data-export.md)).

Comments left about Juristid's own pages are not in it; `feedback_export` has them.

## Amendment 27.12.2026 — a permanently deleted Teema is not in an export (owner's decision)

* **Left out.** A Teema deleted for good has no folder and no line in the lists, and it is not
  counted. In `andmed/` the rows other rows point at stay, so the tables still load back: the
  Teema's own row, its history, the earlier wordings of its entries and its import records. They
  leave without their text (`catalogue.DELETED_TEEMA_ROWS`), whatever the database still holds.
  `LOEMIND.txt` and `VORMING.txt` say so. What the synchronisation read from its source at the
  time (`LovableSyncSnapshot` and the like) is not a Teema's record and leaves as it was.
* **An export made before.** An export on Haldus → Eksport is not handed out once a Teema in it
  has been deleted for good, or a file in it has been locked by the virus check, after the export
  began (`requests.outdated`). It is asked at every download, so nothing has to run first. The page
  says «Vananenud»; its files go after their days or with «Kustuta», as before.
