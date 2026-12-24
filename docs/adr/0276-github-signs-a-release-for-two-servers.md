# ADR 0276: GitHub writes and signs a release, for the test server and for the live one

**Status:** accepted 24.12.2026. No key has been made and nothing has been signed. How the test server adds the second
signature and a version is published is a change of its own.

## Context

A server installs only a signed release (ADR 0272), and a live server wants two signatures: GitHub's, and the test
server's after the version has run there. Something has to write the document, get the facts in it right, and hold
GitHub's key.

## Decision

1. **A person names three things:** the image that `release-image.yml` built, the version's name, and the versions it may
   follow. Data steps are the fourth, when there are any. Everything else is worked out by `scripts/ci/plan_release.py`
   and `scripts/ci/write_release.sh`, or the run is refused.
2. **The migrations are all that the oldest followed version lacks,** Django's own included, read from the code of each
   version. The updater takes out those a database already has.
3. **Refused, because it could never install or would harm:** a version that leaves out a migration a server may already
   have, such as a repair cut from an older version; one that lets a server skip an earlier version's data step; one that
   was released before.
4. **"The previous version works on the new schema" is not a box to tick.** It is true only when
   `previous-on-new-schema.yml` passed on main, for this very commit and for every followed version with other migrations.
5. **Two documents for every version,** the same but for the class: one for the test server, one for live servers. Both are
   signed here, by two keys, so what the test server later confirms is a document GitHub already signed.
6. **The way back is written and signed at the same time** and put beside them, when there is one. The run says why when
   there is none. Releases take even numbers; the odd number after each is kept for its way back.
7. **Three jobs.** The one that runs our code has no key. The one with a key checks nothing out and runs none of our code.
   The one that may write a release has no key, and checks every signature against `deploy/release-signers` first.
8. **Each key is a secret of its own environment** (`release-test`, `release-live`), which only main may use.
9. **It makes `test-<number>`, never `live-<number>`.** The live document lies in it, readable by anybody and useless
   without the second signature. GitHub shows a release when all its files are there, not before.

## Consequences

Until the keys are made and `deploy/release-signers` lists them, the workflow stops at its first signature. Whoever can
merge to main or change the repository's settings can use both of GitHub's keys; that is why a live server does not
settle for them.
