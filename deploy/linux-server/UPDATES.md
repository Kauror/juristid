# Automatic updates: a guide for the server's administrator

The server looks for a new version every 15 minutes, checks its signature, and installs it at the right time: backup,
change, trial start, opening. When a step fails, it puts the previous version back by itself. Nobody signs in to the
server for this, and the server needs no GitHub account. Why it is built this way: docs/adr/0272, 0273 and 0274.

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
   beside it. **Compare the keys' fingerprints with the ones you were given another way**, for example by phone:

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

A pause does not leave a started update half done: that one is finished or put back first.

## When a message says that a person is needed

The updater has stopped and does nothing more until the file `NEEDS-A-PERSON` is removed. Read `status.json` and the
attempt's `log`, and call Juristid's developers before changing anything. The backup set and the changed database
(`juristid_failed_…`) are both kept.

* The site is closed: the way back failed. When the cause is gone (for example a full disk), remove `NEEDS-A-PERSON`. The
  next run finishes the way back.
* The site is open and something does not work: the previous version is not proven on the changed database, so the updater
  did not step back. The way forward is a new release.

A `juristid_failed_…` database is dropped by a person, once the developers say that it is no longer needed.

## When a message says that an update waits for IT

The release needs newer host files. The updater never replaces its own scripts, the Compose file, settings or
secrets. Install the host files you are sent as in step 1; the next run goes on by itself.
