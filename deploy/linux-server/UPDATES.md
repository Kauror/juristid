# Updates: a guide for the server's administrator

The server looks for a new version every 15 minutes, checks its two signatures, downloads it and shows it in the app
(Haldus → Versiooni uuendamine). **Nothing installs until an administrator of the app presses the button there.** Then the
server does the rest: backup, change, trial start, opening. When a step fails, it puts the previous version back by itself.
Nobody signs in to the server for this, and the server needs no GitHub account. Why it is built this way: docs/adr/0272,
0273 and 0275. What is different on Unraid: [`../unraid-main/UPDATES.md`](../unraid-main/UPDATES.md).

## What it needs

* Linux with systemd, Docker with Compose 2.24 or later, bash, `jq`, `curl`, `gzip`, `flock`, `ssh-keygen` (OpenSSH 8.2 or
  later) and GNU coreutils.
* Outgoing HTTPS to `api.github.com`, `github.com` and `*.githubusercontent.com`. Nothing incoming.
* Root for the service, because it controls Docker.
* Free disk space for one image archive, one backup set and a second copy of the database, on top of
  `UPDATE_MINIMUM_FREE_GIB`.

## Installing it, once

1. Put the host files at `/opt/juristid`, owned by root and writable only by root.
2. Copy `juristid-update.env.example` to `/etc/juristid/update.env` (root, mode 600) and fill it in. Put the public keys
   beside it as `release-signers`: two kinds, `juristid-release-live` and `juristid-publish-live`, each with a spare.
   **Compare the keys' fingerprints with the ones you were given another way**, for example by phone:

       ssh-keygen -lf <(awk '{print $(NF-2), $(NF-1), $NF}' /etc/juristid/release-signers)

3. Write down what runs now. The updater refuses to work without this file:

       install -d -m 700 /srv/juristid/update
       printf 'SEQUENCE=0\nREVISION=%s\n' "$(docker exec juristid-main-web cat /app/GIT_SHA)" \
         > /srv/juristid/update/installed

4. Copy the two unit files to `/etc/systemd/system/` and start the timer:

       systemctl daemon-reload
       systemctl enable --now juristid-update.timer

## Looking and stopping

Everything is under `<data root>/update/`.

| What | Where |
|---|---|
| How the last update ended | `status.json` |
| Every update so far | `history.log` |
| The details of one update | `attempts/<sequence>-<time>/` |
| Stop updates for now | create the file `PAUSED`; remove it to go on |

Is the timer alive? The first command shows its last and next run, the second when GitHub last answered:

    systemctl list-timers juristid-update.timer
    date -d "@$(cat /srv/juristid/update/last-contact)"

During a pause the app offers nothing, and a request made just before does not start. A pause does not leave a started
update half done: that one is finished or put back first.

## The page people see while the app is closed

During an update the app is stopped, so the web server in front of it has to answer. Have it show `closed.html` from this
folder, with status 503, whenever the app does not answer. The file loads nothing else, and opens the app again by itself.

## When a key is lost or may be in the wrong hands

`release-signers` lists the public keys this server believes. No release can change it. For each of the two kinds of
signature it holds the key in use and a spare.

* **A key is lost.** Nothing to do on the server: the developers sign with the spare. Add the new spare they send you at a
  convenient time, and remove the lost key's line.
* **A key may be in the wrong hands.** Create `PAUSED`. Remove that key's line from `release-signers`. Compare the
  fingerprints of the lines that stay (the command in step 2 above) with the developers by phone, on a number you already
  have, not one from the message about it. Remove `PAUSED`.
* **Both keys of one kind are gone.** The developers make new ones. Enter them and compare the fingerprints by phone, as at
  the installation.

## When a message says that a person is needed

The updater has stopped and does nothing more until the file `NEEDS-A-PERSON` is removed. Read `status.json` and the
attempt's `log`, and call Juristid's developers before changing anything. The backup set and the changed database
(`juristid_failed_…`) are both kept.

* The site is closed: the way back failed. When the cause is gone (for example a full disk), remove `NEEDS-A-PERSON`. The
  next run finishes the way back.
* The site is open and something does not work: the previous version is not proven on the changed database, so the updater
  did not step back. The way forward is a new release.

* The site is closed: a data step deleted or changed stored files. Their bytes are in the backup root's `evidence/`
  folder. Put them back together with the developers, then remove `NEEDS-A-PERSON`.

## Databases that a way back kept

After a way back, the changed database stays beside the restored one, in the same PostgreSQL, under a name such as
`juristid_failed_12_20270115020304` or `juristid_partial_20270115020304`. **It is a complete copy of confidential data and takes as
much space as the real one.** `status.json` names every such database (`kept_databases`), and a refusal for lack of space
names them too. Nothing removes them by itself: that is a person's job, and is soon done.

Ask the developers whether it is still needed for finding the fault. Then list them and drop that one:

    docker exec juristid-main-db psql -U juristid -d postgres -c '\l juristid_*'
    docker exec juristid-main-db psql -U juristid -d postgres -c 'DROP DATABASE juristid_failed_12_20270115020304'

Never drop the one called `juristid`: that is the real one.

## When a message says that an update waits for IT

The release needs newer host files. The updater never replaces its own scripts, the Compose file, settings or
secrets. Install the host files you are sent as in step 1; the next run goes on by itself. Where they are a Git checkout,
`juristid-host-files.sh --config /etc/juristid/update.env` does it (docs/adr/0287).

## Only on the test server that publishes

A live server skips this. The test server installs versions in the same way, with `UPDATE_KEY_CLASS=test` and the
`juristid-release-test` keys in `release-signers`. To publish for the live servers from its app as well (docs/adr/0280), it
needs OpenSSL, OpenSSH 8.4 or later, and in `release-signers` the public keys that a live server has too: it checks both
signatures itself before it sends anything.

1. Fill in the three `UPDATE_PUBLISH_…` lines of `update.env`. The three files are root's, mode 600, and lie outside the
   data root and every backup. The publishing key has a passphrase; without one the script refuses it.
2. Run the script every minute, after the updater:

       /opt/juristid/scripts/deploy/juristid-publish.sh --config /etc/juristid/update.env

   It never runs at the same moment as `juristid-update-tick.sh`: the one that comes second waits for its next minute.
3. Look at what it says. `publishing is off: …` names the setting that is wrong. Without the three settings it does
   nothing and says nothing.

When the page says «GitHub ei vasta» while updates still arrive, the token's time is probably up: put a new one in the
file. `PAUSED` stops publishing too, but not «Võta tagasi».

To take a published version back while the test server's app is down, somebody who may start workflows in the repository
runs this, with the number from the release's tag `live-<number>`:

    gh workflow run publish-release.yml -f action=withdraw -f sequence=<number>

A live server that has installed the version keeps it.
