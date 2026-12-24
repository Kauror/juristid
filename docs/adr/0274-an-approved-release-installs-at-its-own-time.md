# ADR 0274: An approved release installs at its own time

**Status:** accepted 23.12.2026. Rule 2 is replaced by ADR 0275: nothing installs until an administrator starts it. The
rest stands, except that the timer runs every minute and asks GitHub every 15.

## Context

ADR 0273 installs a release that lies in a folder. Something has to bring it there, choose the moment, notice when the new
version fails after opening, and tell people, on a server where nobody signs in.

## Decision

`scripts/deploy/juristid-update-tick.sh` runs from a systemd timer every 15 minutes.

1. **It asks, nobody pushes.** The server reads the repository's public releases over HTTPS without a login. The tag
   `<class>-<sequence>` is a hint about what to try first; only the signature decides.
2. **Three kinds of moment.** *Urgent* goes at once. *Chosen* goes from its time for two hours, and a missed one goes with
   the ordinary ones, so a server that was off at night does not close the site at ten in the morning.
   A release with data steps is never ordinary, and a missed one waits for a new release and tells somebody: when it fails
   after opening a person has to decide, and at night nobody is there. *Ordinary* goes in
   the night hours in the settings.
3. **A return release that is approved before its update was installed calls that update off.** So one button serves both
   before and after.
4. **Half an hour of watching after opening**, inside `juristid-update.sh`: three bad looks in a row put the previous version
   back on the same database, when it is proven there. The release counts as installed only after that.
5. **Messages through the monitor's command**, at most one a day for one thing: installed, went back, a person is needed, IT
   is needed, a release with data steps missed its time, no contact with GitHub for three days. A test server sends none. Nothing is sent to GitHub.
6. **It cleans up after itself only:** its downloads, and images it loaded itself, keeping the running one and the one
   before. On a test server, where the nightly backup and its retention rest, it keeps the last two of its own backup sets.

The unit files, a settings example and IT's guide are in `deploy/linux-server/`.

## Alternatives

* *GitHub signs in to the server and installs.* It needs a way in from outside and a login kept at GitHub.
* *The «latest release» address.* It knows one newest release for everybody, and here test and live releases and
  return releases stand side by side.

## Consequences

The locks are held during the watch, so the night hours must stay clear of the backup and the nightly jobs. Up to 60 requests
an hour from one address are free at GitHub without a login; the timer makes four. A renamed or moved repository is one
setting on the server.
