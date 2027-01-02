# ADR 0287: The live server installs releases by itself, when a person presses

**Status:** accepted 2.1.2027. Built; not set up on any server, and no key has been made.

## Context

Until now every release was built at GitHub and then carried to the server and installed by hand, from one person's
computer. The product owner decided on 2.1.2027 that no part of this may depend on a computer that is not always on.

The updater of ADR 0272 to 0276 does this work on the server itself: «Uuenda» in the app, then backup, change, trial start
and opening, and the way back when a step fails. It was written for the Chamber's future servers, and four things kept the
present live server from using it. It asks for a second signature that only a test server can make, and there is none. Its
timer is systemd's, and Unraid has no systemd. The checks of a release lived in a folder on the releaser's computer. And it
never replaces the server's own scripts and Compose file, which every seventh or so release changes.

## Decision

1. **A live server without a test server before it takes one signature.** `UPDATE_SIGNATURES=1` in the server's own settings
   file says so; the default stays 2, and a test server can't have 1. The server then reads the releases `test-<number>`,
   where GitHub's signed document for live servers lies, and nothing else changes: the same checks of the document, the
   sequence, the version it follows, the archive and the image. What is lost is the proof that a person saw the version run
   somewhere else first. What stands in its place is the press of an administrator, the trial start on the server's own
   data before the site opens, and the way back.
2. **With one signature nobody can mark a release urgent,** because that mark is in the second document. So a running
   version that is not ready itself is written in the log and does not stop the update: the trial start decides.
3. **Unraid's own schedule starts it.** `deploy/unraid-main/cron/juristid-update.cron` runs
   `juristid-update-tick.sh` every minute. The script's own lock ends a minute that comes while another works, and an
   update runs inside the minute that started it.
4. **A release carries its own checks.** `manage.py release_checks` opens the main pages, the newest open and the newest
   closed Teema as the head of the department and as the lawyer with the most open Teemad, on the real data, each in a
   transaction that is rolled back. The trial start runs it from the new image before the site opens; a page that does not
   open sends the update back. A release that leaves the database as it is
   has them run before the site closes as well, so there a false alarm closes nothing. A return is not held back by them.
   It prints the names of the pages and the kind of error, never a title, a person or an
   address. What a release changes beyond that is checked by its tests before it is signed.
5. **The ChatGPT connection is brought along.** After migrations the new version's list of what the connection's database
   roles may read is applied again, without touching their passwords, and each of its services has to pass its own start-up
   check before the site opens.
6. **One command renews the server's own files.** `juristid-host-files.sh --config FILE` takes the commit that the waiting
   release's signed document names, shows which files change, asks, and moves the server's checkout there. It starts and
   stops nothing. It refuses during an unfinished update, beside another job, over files changed by hand, and it takes the
   change back when the new Compose file can't be read. `--back` returns to the files before. Cron files are a second step
   (`--cron`), after the release is installed, because a new schedule may call something only the new version has.
7. **Setting it up is one script,** `juristid-updater-setup.sh`. It makes the signing key in the server's memory and shows
   it once for a person to paste into GitHub, so no other computer is needed. The server keeps the public half.
8. **A release can't forget to say that it needs newer files.** `scripts/ci/assert_host_version.sh` compares the server's
   files between the versions it may follow and the new one, and refuses to build or sign when they differ and
   `scripts/deploy/HOST_VERSION` was not raised. Text files for people do not count.

## Consequences

- A person types on the server only when a release changes the server's own files: one line, and «y».
- The app is closed from before the backup until the trial start has passed, so longer than in the releases made by hand.
- The server's files are renewed before the release is installed, so new files have to work with the version before them.
  They must anyway, because a way back starts the old version on them.
- After the database-role cutover (`deploy/unraid-main/DATABASE-ROLE-CUTOVER.md`) the application may no longer set the
  connection's roles. The start-up check then stops a release that needs a wider list, and a person sets it first.
- Whoever can sign at GitHub can offer this server a version. That is one lock fewer than a server with a test server
  before it has; the key lies in an environment of its own, `sign-release.yml` runs no code of ours beside it (ADR 0276),
  and an offer does nothing until an administrator presses, which takes
  their password and a code from their phone again.
  Whoever can merge to main can use that key (ADR 0276), and an administrator who presses can't see that from the page.
- One key signs for both classes. The split into two served a server that believes the test class, and there is none.
- When the Chamber's own servers take over, `UPDATE_SIGNATURES` goes back to 2 there and this exception ends.
