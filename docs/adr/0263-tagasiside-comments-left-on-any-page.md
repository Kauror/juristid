# 0263 — Tagasiside: comments left on any page, at a spot

Date: 2026-12-18 · Status: **Accepted** (owner's request and decisions of 18.12.2026: «a feedback layer … the comments
are attached to specific pages … everything can be selected, pointed, added comments»; «everybody can see the
comments … you have to be signed in to leave comments … we take a screenshot … add to the left corner … Anna
tagasisidet … when we open the page … the comment is there for everyone on that page»; comments on Teema pages are
«the same for the topic area», a unique page such as a Statistika tab stands alone). Migration `feedback.0001`.

## Context

Feedback on the application reached the developer as prose («on this page, something is off») that had to be
matched to a page and a spot by hand. A comment left in place, with the page, the element, the selected text and a
picture, can be read and fixed directly, by a person or by Claude.

## Decision

1. **One table, one app.** `app/feedback`, `PageComment`: number (`TS-0042`), author, page type (the resolved
   route, e.g. `matters:matter_documents`), page family, address (path and query, never a host), page title,
   Teema, the element's CSS path, its text and the nearest heading, the selected text with 60 characters around
   it, the click's position inside the element, the comment (≤ 4,000 characters), a PNG screenshot (≤ 1.5 MB,
   in the row, so the database backup holds it), the browser's window size, theme and text size, and a status
   (OPEN, FIXED, WONT_FIX) with who closed it, when and a note.
2. **Page type from the server.** The browser sends the address; `app.feedback.pages.page_for` resolves it
   against the URL configuration and refuses anything that is not a page of Juristid. Every Teema tab
   (`matters:matter_*` with a Teema id) is one family, `teema` («Teema leht»), with the Teema kept on the comment
   as context; any other route is its own family. Comments on the same CSS path on several pages of a family
   are shown together («Sama koht 3 lehel»).
3. **Who.** Anybody signed in as a person (any role; never the shared gate's sentinel) leaves comments. Every
   reader of business content sees every comment, on the page and in Haldus → Rakendus → Tagasiside, without the
   administrator sign-in; somebody without business access sees their own, and all of them through a verified
   administrator session. The author, the department head and a verified administrator change the status; the
   author (while open) or a verified administrator edits or deletes.
4. **The page.** «Anna tagasisidet» floats in the bottom-left corner of every page for a person. It switches a
   pointing tool on: the element under the cursor is outlined, a click picks it (links, buttons and forms do not
   fire), selected text picks the selection; a panel takes the comment (`Salvesta`, `Tühista`). The open comments
   on the address are numbered markers at their spots for everybody who sees them; a click opens one (text,
   picture, `Parandatud`, `Kustuta` where allowed). A comment whose element is gone waits in a tray above the
   button. `#tagasiside-<id>` opens one (Haldus «Ava leht»).
5. **The picture.** Made in the browser by html2canvas-pro 2.6.9 (MIT, `static/vendor/`, recorded in
   `tools/vendored.toml`), loaded only when a comment is saved; the page's Content-Security-Policy is unchanged.
   Elements the browser does not show (a closed `<details>`, `hidden`) are left out of the copy it draws. Inline
   SVG icons are drawn through `data:` images, which `img-src 'self'` refuses: they are missing from the picture,
   and that is accepted rather than widening the policy. A picture that fails or is too large is left out; the
   comment is kept. Pictures are cleared 180 days after their comment closed
   by the nightly `maintenance` step (or `manage.py feedback_clear_screenshots`); the text stays.
6. **For Claude.** Two read tools on the signed-in MCP connection, `list_feedback` (grouped by family, 50 per
   page) and `get_feedback` (one by number), never built for the anonymous endpoint; on the host
   `manage.py feedback_export --out <dir>` (JSON plus PNGs) and `manage.py feedback_resolve TS-0042 --note …`.
   Haldus «Lae alla» gives the same JSON and PNGs as a zip. No MCP write tool: closing is a Haldus click or the
   host command.
7. **Limits.** 60 comments per person per hour; field lengths are cut on the server; the JSON body ≤ 2.5 MB.

## Consequences

- The people using Juristid point at what is wrong instead of describing it, and the list is grouped the way fixes
  are made: once per page template.
- The comments are internal notes about the tool, not business records: no Teema history row, no notification.
- Removing the feature is the app, its migration, `templates/components/feedback.html`, the two static files and the
  vendored library, the Haldus item and the two MCP tools.

## Amendment, 2026-12-22

**«Anna tagasisidet» is a pencil icon on the top bar** (owner, choice 7), beside the bell, so it covers no text. Everything
it opens is unchanged.

## Amendment, 2026-12-25

**«Anna tagasisidet» is back in the bottom-left corner, with its words** (owner: «The pencil there is very easy to
miss»). This replaces the amendment of 22.12.2026; the icon on the top bar is gone, so there is one button. It floats
over the page again, and nothing has to stay under it: the page ends with 60 px of room, a control reached by Tab
stops above the button, and the preview sheet on a phone, which scrolls by itself, has the same room at its end.
