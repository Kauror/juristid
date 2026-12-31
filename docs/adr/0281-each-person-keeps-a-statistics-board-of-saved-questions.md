# 0281 — Each person keeps a statistics board, and a tile is a saved question, not a saved number

Date: 2026-12-25 · Status: **Accepted** (owner's request and approval of 25.12.2026; the wishes about the layout: «up to
in 3 rows. It has to be masonry, so it fills out the empty areas. The user can say if it's wide, or if it's 3 out of 3,
2 or 2/3, 1/3 … The titles have to be changeable»). **Additive migrations** `reporting.0007` and, for
the amendments below, `reporting.0008` and `reporting.0009`.

## Context

Statistika has some fifty blocks on three tabs. A reader who follows five of them opens three pages and scrolls to
each. The owner wants one page of a person's own choosing.

## Decision

1. **A tab, «Minu statistika töölaud»**, last on Statistika (`/statistika/toolaud/`); moved by §17. One board per person, seen by
   nobody else. No route has a parameter that names a person, and another person's tile is a 404.
2. **A tile keeps the question, never the answer.** `reporting.BoardTile` holds a block's key, its filters in the
   page's own form, a name, a view, a width and a place. The figures are read when the board is opened, as the person
   who opens it, by the functions the block's own page calls (`opinion_views.figures_for`, `services.compute`), and
   drawn by the same partials. A tile therefore shows its page's number, and nothing on it can go stale. No AI is asked.
3. **The board has one period** (`BoardSettings.period`), the shared choices of ADR 0261, kept by key: «Käesolev
   aasta» moves with the calendar. It is the default. Each tile's foot names the span its figures are for; a count of
   now reads «Hetkeseis», and a block that prints its own dates is left to do so.
4. **What may not be shown is refused at every opening**, not only when the tile was added:
   - the archive's figures to who may not read the archive (ADR 0175);
   - «Koja arvamuste arvestamine» and «Koja ettepanekute arvestamine» under one lawyer's filter, or while the helper is
     not on for the whole department (ADR 0264). They cannot be added so either;
   - a filter that names nobody or nothing any more. The tile says «Seda arvu ei saa enam arvutada.» and never falls
     back to the whole department's figure or to a zero.
5. **Bounded.** 12 tiles; keys only from `board_blocks.BLOCKS`; views from `charts.VIEW_LABELS`; widths 1, 2 or 3
   thirds. Changes lock the person's settings row, so two presses at once cannot pass the limit.
6. **The page is drawn before any figure is read.** Each tile fetches its own, one after another, inside one read-only
   transaction with a 10 second limit on a statement; a tile that passes it, or whose request breaks off, says so and
   can be asked again. The page gives up on a tile after 15 seconds, so one slow tile never holds the others longer.
7. **Layout.** Three columns, two under 1100 px, one on a phone. A tile is placed at the highest place it fits, in the
   saved order, so a later small tile fills a gap; a gap nothing fits is closed by the tile above it. The markup keeps
   the saved order, which is the reading and Tab order. «Liiguta üles», «Liiguta alla» and dragging
   (§16) change it.
8. **A tile's view is its own**, apart from the block's page (ADR 0262). It starts as the person keeps the block there.
9. **Both tables are private**: outside the full export's shared part and withheld from the MCP reader role, because
   which figures a person follows and what they call them is their own.
10. **The person's own figures** (ADR 0223) stand on the board as a second kind of tile. Such a tile keeps the figure's
    key and nothing else: it is read by `my_statistics` for whoever is signed in, so no request can name a person. The
    board's period is written as that page writes one, a calendar year as a year, so the comparison is the page's own.
    A figure known for today only says «Hetkeseis» and reads today under any period.
11. **Suggestions**: eight ready tiles, one fixed list in code (`board_blocks.SUGGESTIONS`), each with the reader's own
    figure. The row is drawn with the page. One request fills in its figures, after the tiles' own, and only once the
    row is open. A suggestion added or hidden leaves the row for good (`BoardSettings.hidden_suggestions`), also when
    the tile is removed later; «Näita soovitusi uuesti» brings back all that do not stand on the board.
12. The board works without a script except for the figures themselves: every change is a form.

## Consequences

- A block added to Statistika is offered on the board through the catalogue; one removed leaves tiles that say so.
- «Taasta plokkide vaikeseaded» does not touch the board.
- The release that brings the tables applies the MCP reader's grants (`mcp_db_role --apply`, from the new image) after
  the migration and before the swap: a new table is readable by that role by default, and the new `mcp` refuses to
  start while these two are (`juristid.E047`). The previous release starts on the narrowed grants too. After going
  back to it, its own `mcp_db_role --apply` would grant both tables again: revoke them by hand if it is run.
- `bounded_statement_timeout` moved from the MCP server to `app/core`, since a page now needs it too.

## Amendment, 2026-12-25: a «Küsi» answer on the board, and a tile's own period

Owner's approval of 25.12.2026. **Additive migration** `reporting.0008`. Decision 2 stands: what is kept is the read,
never its numbers.

13. **A table of a «Küsi» answer can be added** when it is a count that can be read again.
    - Where the table is a block of Statistika (a trend, a catalogued metric drawn the same way, «arvestamine» of
      opinions or of proposals) the tile is that block. Otherwise it is of the kind `QUERY` and keeps the read itself:
      `get_metric`, `get_opinion_statistics` or `query_data`, its arguments, where the counts stand in its answer, the
      columns and the chart.
    - A list of records, a table that points at a row by its number, an answer about test data and an answer with two
      spans at once get no button. «Arvestamine» narrowed to anything, such as one lawyer, gets none (ADR 0264); its
      tile is the block of decision 4 and says that it cannot be answered if its row has a filter.
    - The request names the question and the table only. Everything the tile keeps is taken from the asker's own stored
      question.
    - **Checked at every opening.** The stored recipe is checked in full, its arguments go through the tool's own
      argument model, and the tool's own reader runs as the person who opens the board. What a release or a change of
      that person's access has made unreadable says so, and shows no number. No AI is asked, and the tile works while
      «Küsi» is off.
    - The read is stored as one JSON text beside the title. Release r209 puts every tile's filters in a set, so a list
      among them would break Statistika's pages after going back to it; as it is, r209 says «Seda arvu ei saa enam
      arvutada.» on such a tile and keeps the row.
    - A stored answer in a form today's reads do not take has no button; it never stops the page.
    - The tile stays when the question is deleted. It keeps the day it was asked and the sentence that says how it was
      counted, and no link to the question but its number as text, by which the page knows a table already added.
      Both stand under «Kuidas see arvutati» in the tile's menu (KO 26.12.2026), not on the tile.
    - `app.mcp_server` owns the reads and already imports `app.reporting`; it registers its reader there
      (`app.reporting.saved_query`), so there is no import back.
14. **A saved answer has a period of its own**, or follows the board's («Järgi töölaua perioodi»). It starts on the
    question's: this year moves with the calendar, a past year does not. Only periods the read can be made for exactly
    are offered; if the board's cannot, the tile keeps its own. Its foot names the span and no more, and so does its menu's one row for the period
    (KO 26.12.2026). A question with one end
    open («alates 1.6.2025») keeps it. A saved name that would still say a year ties the tile to that year.
    A longer period may have more rows than the tool answers a caller with (50, at most 100): the tile reads as many as
    a table draws, 200, unless the question asked for a few, and says «(esimesed 200 rida)» if there are still more.
    A limit of 50 or more is read as a ceiling: a saved question cannot tell «the 50 largest» from one.
15. **A check for the release**: `manage.py check_board_tiles` counts, by state, the tiles that can still be
    answered. It writes nothing and prints no name, owner or figure. Run it after a release that changes a read, a metric or a block.

## Amendment, 2026-12-26: the board is read, and changed on request

Owner's word of 26.12.2026. No migration.

16. **The settings show only while the board is being changed.** A pen at the top right shows them and «Valmis» puts
    them away: «Lisa plokk», «Soovitused», and each tile's grip, name pencil and menu. The board's period and a tile's
    own view stay, since they choose what is read.
    - The state is in the address (`?muuda=1`), so it works without a script and outlives a reload; it is not kept for
      the person. A change made on the board leads back to it. A board with nothing on it is always open for changes.
    - The suggestions' figures are read only once their row is shown.
    - **Dragging.** A tile is picked up anywhere with a mouse, by its grip with a finger. The others give way as they
      will stand; the server is told when it is put down, by the tile it goes before, so a tile that is gone meanwhile
      refuses the move and the page is read again. Escape puts it back. «Liiguta üles» and «Liiguta alla» do the same
      from the keyboard.
    - A suggestion and a tile of the person's own figures no longer say «Minu statistika»: the name does.

## Amendment, 2026-12-26: the board is «Minu statistika»

Owner's word of 26.12.2026: «let's move minu statistika töölaud from under statistika to minu asjad … So minu statistika
under minu asjad … will become the new minu statistika töölaud». **Additive migration** `reporting.0009`.

17. **The board is the page «Minu statistika» under Minu asjad** (`matters:my_board`, `/minu-asjad/statistika/`), and no
    longer a tab of Statistika.
    - The page of ADR 0223 stands one step below it (`matters:my_statistics`, `/minu-asjad/statistika/arvud/`) and loses
      nothing: a panel's number opens it with that figure's chart and records. It has no tab of its own.
    - Old addresses lead on: `/statistika/toolaud/` to the board, and the board's own address with a figure or a period
      of ADR 0223 in it to that figure. The addresses that change a tile stay where they were.
    - **It starts with every figure of the person's own**, in that page's order. They are not stored until the person
      changes something: opening the board writes nothing. Their ids are made from the person and the figure, so the
      change finds the panel it was made on. `BoardSettings.started` remembers that a board has been changed, so one its
      person emptied stays empty. A board that held tiles before this keeps them, and nothing is added to it.
    - The eight figures count among the twelve tiles.
    - Places at most 32 pixels apart in height count as one height, and a tile takes the leftmost of them: a tile one
      line shorter than its neighbours no longer draws the next one under itself and leaves a hole in the row.
    - The tiles of the person's own figures are **one read**: the first of them asks for all and its answer carries the
      others to their places. Read one after another they took 4.1 s on 4640 Teemad; together they take what the page
      of ADR 0223 takes (0.5 s). If that answer fails, each of the others asks for itself.
    - That page can be reached whatever is on the board: on Minu asjad «SEL KUUL» and «SEL AASTAL» open its month and
      its year.

## Amendment, 2026-12-28: small numbers on top

Owner's word of 28.12.2026: «allow to put, I don't know, maybe four columns up top, which are smaller ones … the simple,
very simple things that only show one number … the first row could be 4 or 5 columns, and the next one could be up to 3».
**Migration** `reporting.0010`.

18. **A single number may be small** (`width` 0, `board_blocks.SMALL`): the person's own figures and the number cards of
    Teemad and Tegevus. The small tiles stand on top in rows, everything else under them in thirds as before. A chart, a
    table and the comparison with last year cannot be small; asked for, it is refused.
    - **How many stand in a row** is the person's choice for the whole board, 4 or 5 (`BoardSettings.row_size`, 4 until
      chosen). A window under 1100 pixels has three, a phone two. The tiles of one row are as high as the highest.
    - A number is added small. Its width menu and dragging make it 1/3 and small again; dragged onto the small ones or to
      the free end of their row it becomes small, dragged below them 1/3. Made small from the menu it is the last of the
      small ones, made larger the first below them. «Liiguta üles» and «Liiguta alla» stay among tiles of its own kind.
    - The saved order stays one list, read with the small tiles first, so the order of the markup, of reading and of Tab
      is still the order seen.
    - The grid has 60 columns, of which a third, a quarter and a fifth are all whole numbers, so one placing serves
      both parts. The room between tiles is the tile's own margin.
    - **Boards saved before**: a number one third wide becomes small, in its order; one made wider stays. Names, periods,
      views and the order of the rest do not change. The migration also widens the check on `width`.
    - **The version before this one** reads width 0 as one third and `row_size` has a database default, so going back
      needs the earlier code only.
    - The small tiles still count among the twelve; changed by §20.

## Amendment, 2026-12-28 (2): a number's own period, and room for more numbers

Owner's yes of 28.12.2026 to both: a limit of 12 for the small numbers beside 12 other tiles, and a period of its own
for a single number, «such as last week». No migration: `BoardTile.period` is the column of §14.

19. **A single number may have a period of its own**, or follow the board's («Järgi töölaua perioodi»), chosen in the
    tile's menu as in §14. This holds for the person's own figures and for the number cards that count over a period.
    A number of today («Hetkeseis») has none and is offered none; a chart or a table of Statistika keeps the board's.
    - **«Eelmine nädal»** is the last full week, Monday to Sunday, and moves with the calendar. It is offered to numbers
      only: not on the board's bar, not on Statistika's pages and not for a «Küsi» answer.
    - The tile names its own period above the number, the week with its days (over a new year with their years). A tile that follows the board names
      nothing there, as before.
    - The link opens the same days. An own figure's week opens its page as that week, so the figure is set against the
      week before, as that page does; other periods keep the comparison their page makes.
    - **One read for all own figures.** Tiles asked for together load the person's history once, over the widest span
      any of them needs, whatever number of periods they have.
    - A number stands on the board once, so the same number cannot be shown for two periods side by side.
    - **The version before this one** ignores a stored period on a number: the number follows the board's and says so.
20. **Two limits**: 12 small tiles (`board.MAX_SMALL`) and 12 others (`board.MAX_TILES`). A number made 1/3 wide counts
    among the others. Adding, changing the width and dragging are refused when the part it would go to is full, with a
    sentence that names that part. The version before this one shows a board of more than 12 tiles in full, and adds
    nothing to it.

## Amendment, 2026-12-28 (3): a pen on every block, and the explanation behind ⓘ

Owner's comments of 28.12.2026.

21. **A small pen** stands in a block's tools on Statistika and under a table of «Küsi», in place of the text link. It
    opens «Lisa enda statistika lauale»; pressing that adds the block without leaving the page. Once the block is on the
    board the pen is filled and leads there.
22. **The tile's explanation is behind ⓘ** in its corner: the period with the time of the figures, and the definition.
    A number's own period (§19) stays in sight, because without it the number would be read wrongly. ⓘ is away while
    the board is being changed, when the tile's menu stands there.

## Amendment, 2026-12-31: buttons say what they do

KO, 31.12.2026: «let's fix them all», on a check of every button's name and effect.

23. «Liiguta üles» and «Liiguta alla» are now **«Liiguta ettepoole» and «Liiguta tahapoole»**: they change the place in
    the reading order, which is often sideways on the page.
24. **«Plokke reas» is shown only where its two answers look different**: with a small tile on the board, as before, on a page
    wide enough for five.
