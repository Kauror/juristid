# ADR 0273: An update installs itself and can go back

**Status:** accepted 23.12.2026. This is the installing and the way back. Looking for a release, the hours it
may run in, the watch after opening, messages and the timer: docs/adr/0274.

## Context

Nobody who builds Juristid can sign in to the server it will run on. Today a person runs a release's scripts, reads
their output and decides at every stop. There a script has to do it, and has to leave a working site behind when
something fails.

## Decision

`scripts/deploy/juristid-update.sh` installs one signed release (docs/adr/0272) from a folder. The order and the exit
statuses are in its header. The rules behind it:

1. **It acts only on its own copy.** The files are copied into a folder only root can write to, the copies are verified
   and only they are used. The archive is hashed, then loaded, and the loaded image's id is compared.
2. **Everything that can be refused is refused while the site is open:** the signature, the sequence, the running
   version, the disk, the locks, and the migrations the new version would run on *this* database, which must be exactly
   the signed ones.
3. **The applications stop before the backup.** The set then holds the last saved change, which is what makes a restore
   without loss possible.
4. **What moves is read from what runs.** Every running service on our image moves, the optional ones included. What
   was off stays off.
5. **A trial start before anybody can reach the new version:** the start-up checks, `deployment_readiness`, and the real
   server answering inside a container without a network name.
6. **Going back depends on one question: has the site been open?** Before: the changed database is renamed and kept, the
   backup is restored beside it with `pg_restore --create`, which on PostgreSQL 18 brings the owner, the grants and the
   settings of the database too, and is compared with a fingerprint taken before the change. After: the previous version
   starts on the same database, only if the release says it is proven there and no data step ran (the rule of a return
   release, docs/adr/0272), and its search index is rebuilt when the release had rebuilt it. **No backup is restored
   after opening,** because that would erase work.
7. **A journal, written before each phase.** After a power cut the next run waits until the database answers, and then finishes the way back, or the opening when
   the trial had passed.
8. **When the way back fails, it stops and asks for a person.** Nothing more happens by itself until the file
   `NEEDS-A-PERSON` is removed. A release that did not work is not tried again by itself.
9. **A data step may add stored files, never delete or change one.** Going back restores the database, not the files. So
   the updater lists every stored file, with its size and time, before the steps and compares afterwards. When one is gone
   or changed, the site stays closed for a person; the bytes are in the backup's own pool of files.

10. **After a way back the next release has to fit.** The database keeps the migrations of the version that was opened,
    also after a return release, and the next release signs them again. The new version's own plan says which are
    applied already. What is planned has to be exactly what is signed and not applied yet.
11. **A running version that is not ready itself is named, and the site stays open.** Its `deployment_readiness` is
    asked before anything closes. Not before an urgent release, which may be the repair, or a return, and not when the
    running version is older than its database and says so.
12. **The monitor says nothing about the closed site while an update runs:** its process is alive and holds the host
    lock, no person is waited for, and the attempt began less than two hours ago. Every other check goes on. When the
    daily checks fall inside an update, those that run inside `web` still warn.

It never changes the Compose file, a secret, a timer or itself. `scripts/deploy/HOST_VERSION` is the version of the
host's files; a release that needs a higher one waits for IT.

## Alternatives

* *A ready-made updater that follows an image tag.* It knows no backup, no migration and no way back, and believes
  whoever can push the tag.
* *Two copies of the site side by side.* Both would write to one database during a migration; the site is small
  enough to close for some minutes at night.
* *Restoring with `juristid-restore.sh`.* It rightly refuses a database that holds data, and it leaves the owner, the
  grants and the settings of the database itself to a person.

## Consequences

The site is closed during the backup and the migration. A changed database that was kept is a whole copy of
confidential data, and takes its space until a person removes it; the status file names it. The script is root's and controls Docker, so its folder and settings file belong to root alone. The trial
opens the health page and the front page; the signed-in pages are proven by CI on the same revision, not here.
