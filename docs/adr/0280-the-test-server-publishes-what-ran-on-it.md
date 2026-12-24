# ADR 0280: The test server publishes what ran on it

**Status:** accepted 24.12.2026. Nothing has been published and no key has been made.

## Context

A live server wants two signatures (ADR 0272): GitHub's, which ADR 0276 makes, and one that says this version ran on the
test server and a person published it there. The product owner wants to do that in the app, on the page where the version
was installed.

## Decision

1. **The page on the test server gets «Avalda Koja serverile» and «Võta tagasi».** They are there only when the server's own
   script says something may be published, so a live server never shows them. An administrator who manages accounts presses,
   after a fresh proof of who they are.
2. **The script decides, not the app.** `juristid-publish.sh` offers and signs only when all of it holds: the updater
   installed the version and its watching ended well; nothing is unfinished, failed or paused, and no way back is on offer;
   every running service of ours runs the very image the updater checked, and Docker restarted none; the app answers; and
   GitHub signed the document for live servers, naming the same version, commit and image. The app's request is a number and
   a fingerprint that have to match.
3. **The publishing key is locked with a passphrase that is typed for every publication.** A key without one is refused. The
   app encrypts the passphrase at once for the server (RSA-3072, OAEP, SHA-256) together with the request's number, so it
   opens nothing for another request. The server takes it within a minute, which empties the row, opens it in memory, signs
   and forgets it. It is never on a command line, in a log or on a disk in clear. The table that holds it sealed is closed
   to the ChatGPT connection's database role.
4. **A taken request is never tried twice.** The passphrase is gone, so after a power cut the request ends as failed and a
   person presses again.
5. **GitHub does the publishing.** The server's token can start workflows of this repository and nothing else. The workflow
   `publish-release.yml` has no key. It runs a live server's own check on the document, both signatures and the archive, and
   makes `live-<number>` from the files of `test-<number>`. It publishes nothing older than what is published, and nothing
   that was signed more than half an hour ago or in the future: `publication.json` and its signature are public once used,
   and would otherwise publish a version again after it was taken back.
6. **The server believes GitHub's list, not its own order.** The page says «Avaldatud» when the release is there. After ten
   minutes without it the request ends, and a release that appears later is shown all the same.
7. **«Võta tagasi» deletes `live-<number>`** and needs no passphrase, because it can only take an offer away. For the same
   reason it waits for none of the checks in rule 2: it is there for the newest published version while a service has
   restarted, updates are paused or a person is needed, and when the test server has moved on to a later version. When the
   app itself is down, the same workflow is started by hand (UPDATES.md). A server that has installed the version keeps it.
   The version can be published again, with a new signature.
8. **The way back takes the same road.** `action=return` makes `test-<number + 1>` from the return documents that were signed
   with the version. The test server offers and installs it, and publishes it like any other. While it is on offer, the
   version it takes back cannot be published.
9. **What the page lists as changed** is everything since the version published before.

The database holds the row as it does in ADR 0275: a trigger refuses to delete one, to change who asked for what, or to put
a sealed passphrase back.

## What each one alone can do

* **Whoever can start workflows here,** which the test server's token can: every workflow that is started by hand, not only
  this one. They can take an offer away, send a publication again within half an hour of its signing, and offer the test
  server a way back that GitHub had signed. With `sign-release.yml` they can also get both of GitHub's signatures and offer
  the test server the result: for an image that `release-image.yml` built from a commit main accepted with green checks,
  and for no other, with the name and the data steps that commit has (ADR 0276, rule 1). They choose which such commit, and
  which earlier versions it may follow. They cannot publish: the test server's signature is missing.
* **Whoever can write releases here:** put the files of a version that was taken back in place again, old signatures and all.
  A live server believes them, because it does not look at the publication's age.
* **A broken-into app on the test server:** publish the version that runs there, once it has seen the passphrase typed. It
  cannot name another.
* **Whoever has both of GitHub's keys:** offer the test server a version. A live server sees none of it.
* **Whoever controls the test server while the passphrase is typed** has the publishing key and the token. Through
  `sign-release.yml` they have GitHub's signature too, for a commit main accepted, with its own name and data steps. So they
  can offer live servers a version that did not run on the test server, but nothing that was not reviewed. It installs when
  an administrator there presses.

## Consequences

The server needs OpenSSL, and OpenSSH 8.4 or later. When the token's time is up, publishing ends with «GitHub ei vasta»
until it is renewed; updates go on, because they need no login.

## Alternatives

* *A publish button at GitHub.* One GitHub sign-in would then be enough to reach a live server.
* *A publishing key without a passphrase.* Whoever reads the server's disk could publish.
* *The server uploads the release itself.* Its token would need the right to write to the repository.
