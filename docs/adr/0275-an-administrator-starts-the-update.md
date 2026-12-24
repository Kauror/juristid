# ADR 0275: An administrator starts the update

**Status:** accepted 24.12.2026. Replaces rule 2 of ADR 0274 (when a release installs).

## Context

ADR 0274 installs an approved release at night by itself. The product owner wants the people who use the server to decide:
a version runs on the test server first, is published, the app on the live server shows it, and an administrator there
starts it.

## Decision

1. **The app and the updater meet in the database,** as with Haldus → Eksport (ADR 0268 §10). No port, no shared folder,
   and no access to Docker for the app.
2. **The updater offers.** When a release is downloaded and verified in full, it says so with
   `manage.py version_update report`: what runs, when it last reached GitHub, its night hours, and the offer with the
   SHA-256 of the signed `release.json` and the changes. One row, replaced whole, read strictly.
3. **An administrator who manages accounts asks,** after a fresh proof of who they are: this exact release, tonight or now.
   A release that changes data has only «now», because somebody has to be there. «Now» closes the site ten minutes later.
4. **The updater takes the request** (`due`, `start`), compares it with the release it verified itself, and installs only
   that. It asks GitHub once more, and a release that was withdrawn does not start. Until it is taken the request can be
   cancelled. It waits while another job holds a lock or GitHub is silent; one that missed its time ends, and never starts
   days later.
5. **The updater says what came of it** (`result`), as often as needed until the app has it.
6. **The database holds the row.** A trigger refuses to delete a request, to change who asked for what and when, and any
   step but the listed ones. So the commands the updater runs cannot do more than move a request along.
7. **A version that failed here is not offered to the button again.** One that never started is.
8. Going back after a failure, and finishing an update a power cut interrupted, wait for nobody.

So `release.json` says nothing about when: `kind` and `not_before` are gone from it, and urgency is part of the publication.

9. **Every open page asks once a minute** whether the site closes soon, and shows the line ten minutes ahead. The question
   keeps nobody signed in. While the site is closed the web server in front shows `deploy/linux-server/closed.html`.

## What a broken-into app can do

Start a release both keys have signed at a bad moment, or show something false on the page. It cannot name another image:
the updater never reads one from the database.

## Consequences

Nothing installs unless somebody presses, a security fix included. A closed site cannot show its own page; the web server
in front of it has to.

## Alternatives

* *A click at GitHub and nothing on the live server* (ADR 0274). The people who are affected would not choose the moment.
* *The app starts the updater itself.* It would need rights over Docker, which are rights over the whole server.
