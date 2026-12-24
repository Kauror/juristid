# ADR 0276: GitHub writes and signs a release, for the test server and for the live one

**Status:** accepted 24.12.2026. No key has been made and nothing has been signed. How the test server adds the second
signature and a version is published is a change of its own.

## Context

A server installs only a signed release (ADR 0272), and a live server wants two signatures: GitHub's, and the test
server's after the version has run there. Something has to write the document, get the facts in it right, and hold
GitHub's key.

## Decision

1. **A person names two things:** the image that `release-image.yml` built, and the versions it may follow. Everything else
   is worked out by `scripts/ci/plan_release.py` and `scripts/ci/write_release.sh`, or the run is refused.
   *Changed 24.12.2026, before any key was made:* the version's name and its data steps were typed too. They now stand in
   `deploy/release.toml` and are read from the commit that is signed, so they are reviewed like code. A name is used once.
   A data step is a command written to be one: its name starts with `data_step_`, and it has to lie in the same commit. The
   server refuses any other name as well, whatever is signed. It is a rule for names and not a list, because a list on the
   server would make every new step wait for new host files.
2. **The migrations are all that the oldest followed version lacks,** Django's own included, read from the code of each
   version. The updater takes out those a database already has.
3. **Refused, because it could never install or would harm:** a version that leaves out a migration a server may already
   have, such as a repair cut from an older version; one that lets a server skip an earlier version's data step; one that
   was released before.
4. **"The previous version works on the new schema" is not a box to tick.** It is true only when
   `previous-on-new-schema.yml` passed on main, for this very commit and for every followed version with other migrations.
   A red run costs the choice of the night and the way back, so the signing run says which version was not proved and what
   is lost. A failure that depends on the day is not passed over: first the same test is run on the previous version's own
   database. If it fails there too, either the run is repeated on another day (the same run, "re-run failed jobs", so it
   still counts for this commit), or the test is named with its reason in `ci/previous-on-new-schema.txt`, which makes a
   new commit and so a new image. In both cases the test itself is mended on main, or the next release meets it again.
   The run has to be started while the version is main's newest commit.
5. **Two documents for every version,** the same but for the class: one for the test server, one for live servers. Both are
   signed here, by two keys, so what the test server later confirms is a document GitHub already signed.
6. **The way back is written and signed at the same time** and put beside them, when there is one. The run says why when
   there is none. Releases take even numbers; the odd number after each is kept for its way back.
7. **Three jobs.** The one that runs our code has no key. The one with a key checks nothing out and runs none of our code.
   The one that may write a release has no key, and checks every signature against `deploy/release-signers` first.
8. **Each key is a secret of its own environment** (`release-test`, `release-live`), which only main may use.
9. **A key can be replaced without losing the history.** An earlier release counts when a listed key signed it, or when
   `deploy/release-history.txt` names its tag, class and SHA-256. When a key is taken out, the releases it signed are named
   there in the same reviewed change. The key itself is believed nowhere again, so it cannot add to the history.
10. **It makes `test-<number>`, never `live-<number>`.** The live document lies in it, readable by anybody and useless
   without the second signature. GitHub shows a release when all its files are there, not before.
    Its tag stands on main's newest commit, because GitHub refuses a workflow's token a tag on a commit whose workflow files
    differ from main's. The version's own commit is in the signed document. The first run with a test key has to prove this.

## Consequences

Until the keys are made and `deploy/release-signers` lists them, the workflow stops at its first signature. Whoever can
merge to main or change the repository's settings can use both of GitHub's keys; that is why a live server does not
settle for them.
