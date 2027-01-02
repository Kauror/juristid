# Updates on the Unraid server

What the updater does, what it says and what to do when it needs a person is in
[`../linux-server/UPDATES.md`](../linux-server/UPDATES.md). This page has only what is different on Unraid
([ADR 0287](../../docs/adr/0287-the-live-server-installs-releases-by-itself.md)). Every line goes into the server's own
web terminal. Nothing here is set up until its owner decides so.

## Setting it up, once

1. **At GitHub, before anything else** (the repository's Settings → Environments): make the environments `release-test` and
   `release-live`. In each, under "Deployment branches and tags", choose "Selected branches and tags" and add `main` alone.
   Otherwise every branch could use the key.
2. **On the server**, in the web terminal, with the checkout at a commit that has these files:

       bash /mnt/user/appdata/juristid-main/repo/scripts/deploy/juristid-updater-setup.sh

   It looks first and stops at anything missing. Then it shows the signing key, once. Paste it at GitHub in both
   environments as the secret `RELEASE_SIGNING_KEY`, and write `saved`. The script writes the settings
   (`config/update.env`) and the public key (`config/release-signers`), notes which version runs, looks for a version
   without installing any, and starts the schedule. Neither file comes from the repository, so no release changes them.
3. **In the repository:** the line the script ends with goes into `deploy/release-signers`, by a reviewed change.
   `sign-release.yml` checks its own signatures against it.

From then on a new version appears in the app, under Haldus → Versiooni uuendamine, and waits there for the press.

**The first release** should change nothing in the database. Then the updater opens its pages beside the running version
before it closes anything, and a check that is wrong costs no closure. To see that before pressing, when the app offers it:

    cd /mnt/user/appdata/juristid-main
    bash repo/scripts/deploy/juristid-update.sh --config config/update.env --release-dir "update/downloads/$(cat update/offer)" --check

It changes nothing and ends with `MAY BE INSTALLED`.

## Who can do what

* **Sign a version:** whoever may start workflows in the repository starts `sign-release.yml`, by hand or from a cloud
  session that works for them. It signs only an image that GitHub built from `main`. The two environments let only `main`
  use the key; they ask nobody to approve, unless "Required reviewers" is switched on there as well.
* **Change what is on `main`:** whoever may merge. That is the real lock on what can be signed.
* **Install it:** an administrator of the app who manages accounts. The press asks for their password and a code from their
  phone again. With one signature this is the only step in which a person looks at the version itself.

When the key may be in the wrong hands or is lost: delete both secrets at GitHub, run the script with `--new-key`, and do
step 3 again, with the releases the old key signed named in `deploy/release-history.txt` (ADR 0276).

## When the app says that a version waits for newer files on the server

    bash /mnt/user/appdata/juristid-main/repo/scripts/deploy/juristid-host-files.sh --config /mnt/user/appdata/juristid-main/config/update.env

It shows which files change and asks. Answer `y`. The site goes on as it is, and within a few minutes the app offers the
version. When the command's last line names `--cron`, run it once more with `--cron` at the end **after** the version is
installed. The way back to the files before is `--back`.

## Stopping it

    touch /mnt/user/appdata/juristid-main/update/PAUSED

Remove the file to go on. Releases made by hand and the updater take the same locks, so neither starts beside the other;
after a release by hand, the file `update/installed` has to name the version that runs, or the updater stops and says so.
