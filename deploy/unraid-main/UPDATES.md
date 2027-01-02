# Updates on the Unraid server

What the updater does, what it says and what to do when it needs a person is in
[`../linux-server/UPDATES.md`](../linux-server/UPDATES.md). This page has only what is different on Unraid
([ADR 0287](../../docs/adr/0287-the-live-server-installs-releases-by-itself.md)). Every line goes into the server's own
web terminal. Nothing here is set up until its owner decides so.

## Setting it up, once

The server's checkout has to be at a commit with these files first.

1. The settings and the public keys. They lie in `config/`, so no release changes them:

       cd /mnt/user/appdata/juristid-main
       install -m 600 repo/deploy/linux-server/juristid-update.env.example config/update.env
       install -m 600 repo/deploy/release-signers config/release-signers

   **Compare the keys' fingerprints** with the ones you were given another way:

       ssh-keygen -lf <(awk '{print $(NF-2), $(NF-1), $NF}' config/release-signers)

2. Fill in `config/update.env`:

   | Line | Here |
   |---|---|
   | `UPDATE_KEY_CLASS` | `live` |
   | `UPDATE_SIGNATURES` | `1`: there is no test server before this one |
   | `UPDATE_SIGNERS_FILE` | `/mnt/user/appdata/juristid-main/config/release-signers` |
   | `UPDATE_REPOSITORY` | this repository, owner/name |
   | `UPDATE_COMPOSE_FILE` | `/mnt/user/appdata/juristid-main/repo/deploy/unraid-main/compose.yml` |
   | `UPDATE_DATA_ROOT` | `/mnt/user/appdata/juristid-main` |
   | `UPDATE_BACKUP_ROOT` | `/mnt/user/backups/juristid-main` |
   | `UPDATE_NIGHT_FROM`, `UPDATE_NIGHT_UNTIL` | Tallinn time, clear of the backup, the nightly jobs and the host's own |
   | `UPDATE_NOTIFY` | the monitor's own command (`MONITOR_NOTIFY`) |

3. Write down what runs now, and only once:

       install -d -m 700 update
       printf 'SEQUENCE=0\nREVISION=%s\n' "$(docker exec juristid-main-web cat /app/GIT_SHA)" > update/installed

4. One run by hand. It installs nothing; it says what is wrong with a setting, or what it found:

       bash repo/scripts/deploy/juristid-update-tick.sh --config config/update.env

5. The schedule, every minute:

       bash repo/scripts/deploy/juristid-host-files.sh --config config/update.env --cron juristid-update.cron

From then on a new version appears in the app, under Haldus → Versiooni uuendamine, and waits there for the press.

## When the app says that a version waits for newer files on the server

    bash /mnt/user/appdata/juristid-main/repo/scripts/deploy/juristid-host-files.sh --config /mnt/user/appdata/juristid-main/config/update.env

It shows which files change and asks. Answer `y`. The site goes on as it is, and within a few minutes the app offers the
version. When the command's last line names `--cron`, run it once more with `--cron` at the end **after** the version is
installed. The way back to the files before is `--back`.

## Stopping it

    touch /mnt/user/appdata/juristid-main/update/PAUSED

Remove the file to go on. Releases made by hand and the updater take the same locks, so neither starts beside the other;
after a release by hand, the file `update/installed` has to name the version that runs, or the updater stops and says so.
