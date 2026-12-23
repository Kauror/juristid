# 0266 — An open Teema says who else has it open

Date: 2026-12-22 · Status: **Accepted** (owner, 22.12.2026: «Could we add a small notification that somebody else has
this specific thing open at the same time? … For example, Marco has it open»; wording and place approved the same day,
13:54Z: «Yes, this is good»). No migration. Amends nothing; beside ADR 0220's per-field save it is the earlier warning.

## Decision

1. **One small line under the title**, «Praegu avatud ka: Marko», on the Teema page (every tab) and on «Muuda teemat».
   Two people are both named, the reader never is. Nobody else there: no line and no room taken.
2. **It is a word that expires, not a record.** The open page posts to `matters:also_open` when it opens and every
   30 seconds; each word is one entry of the database cache (`core_cache`, ADR 0185's table) that lives 75 seconds.
   Leaving the page sends a last word that removes it at once. No table, no history, no change log and no security log:
   the app cannot say afterwards who read what.
3. **Who may see the Teema decides both halves.** The route is `get_visible_matter` like every other, so an entry is
   written only for, and names are read only by, somebody who may open that Teema.
4. **An open page is not a person working.** The word never restarts an idle clock (`app/accounts/middleware.py`), so a
   Teema left open signs out as it did before. A refused word stops the page asking.
5. **Names are the app's own**: the first name, longer only where two colleagues share it (`app/accounts/naming.py`).

## Consequences

One request per open Teema page and half minute: a session read, the Teema, the people and three cache statements.
A person signed in as the same name in two browsers is not told about themselves. A page whose computer went to sleep is
named for up to 75 seconds more.

## Amendment, 2026-12-22 — a person has left when their last open page has

The page being left and the page opened after it speak in either order, and one of two tabs may be closed while the
other stays: either could take a person who was still there off the line for up to 30 seconds. Each open page now names
itself (`leht`, a random word made when it opens), the entry holds the person's open pages with the moment each falls
silent (at most 20, 40 characters each), and the person is gone when the last one is. Still one cache entry per person
and Teema, no table and no history.
