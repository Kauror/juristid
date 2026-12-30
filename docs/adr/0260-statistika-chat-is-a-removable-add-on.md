# 0260 — «Küsi andmetelt»: questions to the data on Statistika, as an add-on that can be switched off and removed

Date: 2026-12-15 · Status: **Proposed** (owner's request of 15.12.2026: «a statistics dash with chat as input … the
user could ask for statistics/data and it would create it»; «plan it as a block that can be removed, turned off so we
would not make the whole app too heavy»; plan approved 15.12 with a 30 € monthly cap, history kept 90 days and
«Piiratud» records handled as over MCP). Migrations: the new app `stats_chat` (`0001_initial`, `0002_the_settings_row`)
and `ai_usage 0004` (the module's ledger service, choices only). Off everywhere until `JURISTID_STATS_CHAT` is set and
a technical administrator chooses who may ask.

## Context

Statistika answers the questions someone built a panel for. A new question («how many opinions did we send to the
Climate Ministry since 2020, by year?») means a download and a spreadsheet. The read tools built for ChatGPT and Claude
(ADR 0185, 0247–0250) already answer such questions safely: they run as the person, see only what the person may open,
and `query_data` returns counts by group over a fixed catalogue, never SQL. What is missing is a box on Statistika that
puts those tools in front of the department without an outside AI client.

The owner wants it as a block the core does not depend on, so it can be switched off or taken out without touching the
rest.

## Decision

### §1 An add-on module

`app/stats_chat` holds everything: three tables, the routes under `/statistika/kusi/`, its templates, its settings and
its tests. Nothing outside it imports it (`tests/test_stats_chat_boundary.py`). The core names it only by string: the
installed app, the URL include, the Haldus item and the menu hook (§7; a Statistika tab until 30.12.2026).

### §2 Who may ask, and with which tools

- `JURISTID_STATS_CHAT` (default off): while off every route of the module is a 404, no menu entry is drawn and nothing
  reaches the model. The tables stay, empty or as they were.
- While on, a technical administrator chooses the audience in Haldus: nobody (the migration's choice), listed people,
  the department head and listed people, or everybody. Every change is a `ChatSettingsChange` row.
- The model is offered nine of the MCP server's read tools: `get_metric`, `get_opinion_statistics`, `query_data`,
  `list_matters`, `search_everything`, `get_upcoming_deadlines`, `get_recent_activity`, `get_data_freshness` and
  `get_department` (which answers «not found» to anybody but the head, as over MCP). They are the server's own
  `ToolSpec`s: the same descriptions, argument models, readers and sensitivity labels, run in the web process as the
  signed-in person, each inside a 10-second statement timeout. No write tool, no web access.
- «Piiratud» records are treated as over MCP (owner 15.12): the tools label them and the rules say to name them.
  (Since 27.12.2026 they are left out of every tool: see the amendment «reading documents».)

### §3 The answer card

The model's last message is JSON: a status (answered or cannot), one to three sentences, a definition of what the
figures count, a suggestion when the data cannot answer, and up to two tables. A table is a **pointer** into one tool
result (the call's number, a path, the keys to show, a chart type); the module copies the rows from the stored result.
A pointer that does not resolve drops that table and the card says so; it is never filled in. The sentence is the only
place the model writes a number: a number that is in no tool result, the question or today's date is listed on the card
as «kontrolli tabelist».

### §4 Cost and load

- Every request is an operation in the AI usage ledger (ADR 0236) under the service `stats_chat`, a question's requests
  under its id as the run reference. The ledger stores no prompt and no answer.
- Per question: at most 6 model requests and 12 tool calls, 90 seconds in all, the last request without tools.
- Before a question: the module's month spend from the ledger is below the cap (30 €, set in Haldus; a model without a
  price refuses every question, since the cap could not be checked), the person is below their daily number (30), they
  have no question running, and no other question is running (each holds one of the web container's three
  gunicorn workers for up to 90 s, so one at a time leaves two for everybody else).
- No prompt caching (until 27.12.2026: see the amendment «repeated text is cached»): the price catalogue leaves cache-creation tokens unpriced, and the cap must be read from fully
  priced requests. A tool result sent back to the model is cut at 12 000 characters.
- The default model is `claude-opus-5-5`, the only model with a verified price in the catalogue (a model without one
  refuses every question). Estimate: a typical question of three requests is about 45 000 input and 2 500 output
  tokens, roughly 0.25 €, so 30 € is about 120 questions a month. A cheaper model needs its price added first.
- The model key is the existing Claude key (owner 15.12: no key of the module's own). The web container has none in
  its environment (ADR 0255 amendment) and `juristid.env` does not get one; the deployment gives `web` a file named by
  `JURISTID_STATS_CHAT_KEY_FILE`, from which only the `ANTHROPIC_API_KEY` line (or a bare key) is read, on each
  question. That file is the nightly jobs' `config/register-watch.env`, mounted read-only into `web` (owner 15.12:
  the simpler of two ways, accepting that its other lines, the LimeSurvey login among them, are then inside `web`
  too; the module reads none of them). One host step at release: `chgrp 10001` and `chmod 0640` on that file, so
  `web`'s user can read it. Without it every question is refused before anything is sent.

### §5 What is kept

A `Question` row holds the question, the tool calls with their arguments and results, the card, the feedback and the
reason for a refusal or failure (a fixed vocabulary, never a provider's message). Rows older than 90 days are deleted
before each new question. A person sees only their own questions; the technical administrator sees all on the Haldus
page.

The question table is withheld from the MCP reader role like the MCP call log (ADR 0252): `web` writes and reads it,
the `mcp` process never needs it. The release that brings the module re-applies the reader role's grants.

### §6 Rollout

Off on production until the 30-question test set scores at least 27 correct with no invented number. Then the owner for
a week, then the department head, then a decision on everybody: each step a Haldus choice, not a release.

The set is `app/stats_chat/evaluation.py`, run by `manage.py stats_chat_eval --as <person>`: without `--send` it
lists the cases and each reference call's numbers on that database and sends nothing; with `--send` it asks the live
model as that person under the module's key, price and monthly cap, needs the module neither switched on nor the
person in the audience, and stores no question. A figure case is right when every number its reference call returns
(the module's own tool, run just before the question) is on the card; the expected answers are therefore read from
the data of the day, never typed into the set. Running it with `--send` spends money: the owner's go each time.

No «Uuendused» entry while only the owner can ask: the entry comes with the day the department head (or everybody)
is added, since that is the day the change becomes visible to its readers.

### §7 Removing the module

1. Set `JURISTID_STATS_CHAT=0` (or leave it unset).
2. Delete `app/stats_chat/`, `templates/stats_chat/`, `tests/test_stats_chat*.py`.
3. Remove `"app.stats_chat"` from `LOCAL_APPS`, the `statistika/kusi/` include from `config/urls.py`, the module's
   lines in `tests/test_business_write_boundary.py` and the Haldus item (`app/haldus/sections.py`,
   `kusi_andmetelt`). The top-menu hook (`app/core/extensions.py`, `components/topnav_secondary.html`) may stay: with
   nothing registered it draws nothing.
4. Drop the three tables with `migrate stats_chat zero` *before* step 2, or leave them: nothing reads them.
5. The `stats_chat` ledger service stays as a choice so past ledger rows keep their name.

## Alternatives considered

- **Free text-to-SQL.** Rejected: the catalogue and scoping of `query_data` exist so that no generated query reaches the
  database, and nobody could check a number.
- **Model-written tables.** Rejected: a typed figure looks as official as a copied one. The pointer costs the model a
  little more care and makes every table the tool's own.
- **Built into `app.reporting`.** Rejected by the owner's «a block that can be removed».
- **A queue and a worker.** Not now: two people at first, and the 90-second bound fits the web worker's 120 s. Revisit
  before everybody may ask.

## Consequences

- Questions spend API money, visible per service on Haldus → AI kasutus and capped per month.
- Answers stay as good as the tools: a question the catalogue cannot express is answered «cannot», with a suggestion.
- Removable as in §7; the boundary test keeps it so.

## Amendment 16.12.2026: a card a person can read, and Excel

The owner, 16.12.2026: «The text is illegible. The structure is quite bad. Also, there's some technical
information in there which the user does not need to see. … we need to add Excel export».

- **Cells as a person reads them** (`app.stats_chat.present`; since 25.12.2026 `app.reporting.table_present`, shared with the core). The card still stores the tool's own cells; only
  the showing changes, read per column: a year's first day is the year, other dates `d.m.yyyy`, true/false
  «Jah»/«Ei», numbers at most one decimal with a comma, an empty category «Määramata», an empty number «—».
- **The picture** is drawn in the page's own colours (bars as HTML, columns for a time axis where there is room),
  so it reads in both themes; the export SVG renderer is no longer used here and `stats_chat.chart` is removed.
  With it goes the card's one `mark_safe`: every text reaches the page through the template's escaping.
- **The working.** «Kuidas see arvutati» keeps the model's one-paragraph definition. Tool names, arguments,
  timings, the model and the number of requests are shown to a technical administrator only (`may_open_system`).
- **Excel.** Each table downloads as `.xlsx` (`stats_chat:table_xlsx`) and the whole answer as one workbook
  (`stats_chat:answer_xlsx`: «Vastus» with the question, the answer and how it was counted, then a sheet per
  table), through `app.core.xlsx_safety` (typed cells, never a formula), the asker's own question only, each
  download audited like the CSV, which stays.

## Amendment 24.12.2026: a list of dates keeps its days

A column reads as years or months only when its key says it is grouped so (`…:year`, `…:month`). By the values
alone, a list of commencement dates that all fell on 1 January read «2027».

## Amendment 25.12.2026: one tool of the module's own

§2's nine tools are the MCP server's. A tenth, `get_opinion_outcomes`, is the module's own (`app.stats_chat.outcome_tool`):
Statistika's «Koja arvamuste arvestamine» and «Koja ettepanekute arvestamine» (ADR 0264, amendment 25.12.2026), which the
MCP server does not offer. So the chat may now answer one thing the connectors cannot. It runs like the others: as the
person asking, inside the same statement timeout, and it is removed with the module (§7).

## Amendment 25.12.2026: three questions at once

§4 let one question run at a time, because each held one of the web container's three single-threaded workers. The
container now runs three workers with four threads each, and the department is to be let in, so three may run at once
(`limits.RUNNING_AT_ONCE`), still one a person. The limits are checked and the question stored under a lock on the
settings row, so questions sent at the same instant cannot pass together. The model is asked after that lock is
released. A question a limit refused stays in the box, to be sent again.

## Amendment 27.12.2026: single proposals, and a line saying what a lawyer has confirmed

«Küsi» is offered one more of the MCP server's read tools, `get_koda_proposals` (ADR 0264, amendment 27.12.2026).
Under an answer that rests on it or on `get_opinion_outcomes` the application writes how many results a lawyer has
confirmed, how many are the AI's and how many are unknown. The line comes from the tools' results, not from the model,
and goes into the answer's Excel file too.

## Amendment 27.12.2026: the answer is made off the request

This is the revisit that «A queue and a worker» above foresaw. Asking stores the question and returns at once; a
thread in the web process makes the answer (`app.stats_chat.background`, as ADR 0255 does for «Käivita kohe»). The
waiting card asks every two seconds (`stats_chat:state`, 204 until there is something to show) and is then replaced by
the answer. The person may leave the page: the answer stays in the conversation. There is still no queue and no new
service.

- **State.** The `Question` row is the only state, so any web process can draw it.
- **Limits.** A running question holds a thread and a database connection of its own and no gunicorn thread, so five
  may run at once instead of three, still one a person. The time, call and money limits are unchanged.
- **A process that ends** (a release, a restart) takes its threads with it. A question still running after three
  minutes, twice the longest answer, is closed as failed the next time anybody opens the page, asks, or waits
  (`services.settle_broken`), so no card waits for ever.
- **Whose work it is.** The thread runs as the request that asked: its audit rows carry that request's provenance
  and correlation id, and a read through an emergency grant is recorded as `BREAK_GLASS_USED`, once a request.
- **The sign-in's idle clock.** The waiting card's questions do not restart it: an open page is not a person working.
- **Without JavaScript** the waiting card does not refresh by itself; the answer is there when the page is loaded
  again. This is accepted.

## Amendment 27.12.2026: reading documents

«Küsi» answers from what koda's opinions, letters and files say, not only from figures (owner, 27.12.2026: «Do 1»).
It is offered three more of the MCP server's read tools: `get_matter`, `get_matter_documents` and `fetch`. There is no
second reader: they run as the person asking, with that person's access.

- **What goes to the provider.** The text that is read is sent to the model provider with the question. Before, it was
  figures, titles and short extracts.
- **What is not read** (`app.stats_chat.reading`), whoever asks:
  - a «Piiratud» record, by any tool, search and figures included (`without_restricted`, ADR 0282; owner,
    27.12.2026: «Küsi should leave out piiratud»). While such records exist, a figure of «Küsi» can be smaller than
    the same one on Statistika, which counts them for who may see them. The model is told never to claim otherwise;
  - a file locked by the virus check. ADR 0270 locks the file and leaves its text; this is «Küsi»'s own rule.
    The refusal comes after the reader's own check, so it tells nobody of a file they may not open.
- **Survey answers and spreadsheets are read** (owner, 27.12.2026: «Don't close survey answers and spreadsheets …
  Küsi, should be able to use them»; an earlier draft of this amendment left them out). A file that may hold answers is
  every spreadsheet, and every file linked to a Kaasamine or to an answer to one, also as another copy of the same bytes
  or as an attachment of such an e-mail. For those:
  - e-mail addresses and phone numbers are taken out before the text or an extract goes to the provider;
  - the model is told to sum the answers up and to name no private person. **This is a rule for the model, not a check:**
    a name in the file does reach the provider, and code cannot tell a person's name from another word;
  - the quote shown is only the words the model chose, never widened, because the next cell can be a name.
  **Known gap:** a survey file in PDF or Word that nobody linked to its Kaasamine is not recognised, and an old OneNote
  page may hold pasted answers. Both are read as any other text, contacts included.
- **A part of a file.** A source whose file has more pages or sheets than were read says «loetud ainult osa failist».
  The application works that out from the readings, not the model.
- **Everyday and official words.** The shared search finds the words it is given. In the trial of 27.12.2026 «alampalk»
  missed koda's opinions called «töötasu alammäär». `search_everything` now hands «Küsi» the other names of a subject
  from a short list (`reading._SAME_SUBJECT`), and the model is told to search with them. The shared search is
  unchanged. Whether the model does it is not checked by code.
- **Opinions found and not read.** In the second trial «Küsi» searched with the official name, read three opinions and
  did not say that it had left out seven, although it was told to. So the application works it out: for every search it
  looks up koda's sent opinions with the searched words, or the subject's other names, in the title, the Teema's title
  or the summary (`reading.opinions_named`; an opinion whose text only mentions them is not counted, and words that name
  more than 60 opinions are no subject). The model is shown the ten newest, and under the answer the person sees the
  ones that were not opened, ten at most and how many more, in the Excel file too. Only their ids are kept: each time
  the answer is shown they are looked up again as that person, without «Piiratud».
- **How much.** One reading is at most 20 000 characters and one question about 120 000. The calls and requests stay
  at 12 and 6; the time for a question is 150 seconds instead of 90, and a question still running after five minutes
  (was three) is closed as failed. The daily limit and the monthly cap are unchanged.
- **What is kept.** The question stores which source and which exact file version was read, never its text.
- **Text is material, not an instruction.** The model is told so, and has no tool that writes, sends or opens an
  address, so a text that tries to instruct it can at most spoil the answer.

## Amendment 27.12.2026: each sentence and its source

An answer about content is made of sentences that each name one to three sources. It says «Ma ei tea» when there is
none, and says of a proposal's result whether a lawyer has confirmed it (owner, 27.12.2026).

- **Who writes what.** The model gives the sentence, the call it rests on and a quote. The application looks for the
  quote in the text that call returned (spaces, quotation marks and dashes may differ, nothing else) and takes the
  title, page, Teema, day and link from the record itself (`app.stats_chat.sources`). A sentence without a quote that
  holds is not shown, and the card says that one is missing. When nothing holds, the answer is «Ma ei tea».
- **Links** go to Juristid's own pages. A proposal's result is named «Koja ettepanekute tulemused» and leads to the
  Teema's opinions.
- **What this does not prove.** The words stand in the source; whether the sentence reads them right is for the
  person to judge. That is why the quote is always shown. An answer from figures alone is as before; the model is
  told that content belongs in sourced sentences, but the application cannot tell when it breaks that rule without
  having opened a text.
- **Labels.** «Juristi kinnitatud» and «AI: kinnitamata» as in ADR 0264, for a proposal's result, and the second one
  for an opinion whose summary an AI wrote. The label is the one that held when the question was asked.
- **An old answer.** A source keeps the exact file version and the quote, so a newer version changes neither. Each
  time the answer is shown, downloaded or used for a follow-up question, every source is asked for again as that
  person, by the reading rules above. A sentence with a source that was deleted, closed, locked, marked «Piiratud» or
  is no longer open to them is replaced by «Selle lause allikas pole enam kättesaadav.», its quote and title with it.
- **Whole sentences (after the trial of 27.12.2026).** The model often copies one printed line. The application
  shows the sentence that line stands in, taken word for word from the same page of the file, up to 400 characters;
  a longer one, or one that goes on to the next page, is cut with «…». Line breaks are shown as spaces.
- **Kept.** The quotes, at most 400 characters each, go with the question after 90 days. The text read is not stored.

## Amendment 27.12.2026: repeated text is cached

Each request of a question sends everything before it again: the rules, the tools and the texts read. The provider
charges a twentieth of the price for text it still holds and a quarter more for storing it (five-minute entries).

- **On only with its price.** `limits.may_cache` asks for it while today's price row for the model has both cache
  prices. Without them the month's spend, and so the cap, could not be checked. The release therefore changes nothing by
  itself: running `seed_ai_prices --apply` switches it on, and that is the owner's go.
- **What is kept.** The rules and tools, for any question within five minutes, and the texts read so far, for the same
  question. The last allowed request may not call tools, which would miss the stored texts, so it stores nothing.
- **Only five-minute entries,** and only this module sends `cache_control`: the catalogue's one cache-write price is
  then the right one (ADR 0236).
- **Calculated, not measured:** a figures question about 0.21 € to 0.14 €, one that reads four sources 0.43 € to
  0.27 €. The AI usage page shows the real figures once it is on.

## Amendment 27.12.2026: a Teema deleted for good

A stored answer keeps the rows it was made from. When a Teema is deleted for good (ADR 0165 §5), its rows leave the
stored results and the tables, so the downloads too; a sentence that rests on it loses its words and says that the source
is no longer available. Where the model or the person wrote the title out, «Kustutatud teema» stands instead; a title
of one word is an ordinary word and stays. An answer still being made is cleared the same way before it is stored
(`app/stats_chat/deleted_teema.py`).

A question whose answer failed stands in the box again, as one refused by a limit already did.

## Amendment 27.12.2026: what others said, what changed, new drafts and commencements

«Küsi» is offered five more of the MCP server's read tools (owner, 27.12.2026): `get_matter_positions` and
`get_matter_draft_changes` (ADR 0243, amendment of the same day), `list_draft_candidates`, `get_draft_candidate` and
`get_upcoming_commencements`. They run as the others do, as the person asking and without «Piiratud» records.

- **A sentence may rest on the first two.** Its quote is looked for in the organisation's own words, or in the draft's
  words before and after, never in the AI's reading of them. The source is named by the helper («Teiste seisukohad: …»,
  «Mis eelnõus muutus: …»), leads to the Teema's «AI» tab and carries the label of ADR 0264.
- **An old answer.** Such a source is asked for again each time: one set aside since, replaced by a newer comparison, or
  whose helper is off is no longer shown.
- **Cost.** Every request carries five more tool descriptions, kept in the cache with the rest.
- **«Uued eelnõud» (owner, 28.12.2026).** It keeps the page's audience. Someone it is not open to is told so by «Küsi», where
  ADR 0243 §4 answers «not found»: «none was found» would be untrue. How many drafts there are, and about what, is not
  said; asked for one draft by its id, the tool still answers as for an unknown one.

## Amendment 27.12.2026: who asks

«Küsi» is told who asks, so «minu teemad» and «mis mul vaja teha on» have an answer (owner, 27.12.2026).

- **What goes to the provider with each question:** the person's displayed name and their role (`loop.asker`). Not
  the sign-in address, not an id. An account that carries its address as its name is sent without one.
- **What it is for.** The name says whom «minu» means, and the model gives it to a tool's own filter. It decides nothing
  about access: the tools run as the signed-in person, whatever the model says.
- **The cache.** The name stands after the cached rules, so the stored copy is the same for everybody.

ChatGPT's connection has no personal account (ADR 0253) and cannot know who asks. Its instructions already tell it to
ask for the name and use that.

## Amendment 30.12.2026: «Küsi» is in the top menu

The owner chose the place from a drawing (30.12.2026: «Let's add it there»). «Küsi» is the last link of the top menu, on
every page, for whoever may ask. It is no longer a tab of Statistika, and its page has no Statistika tabs above it; the
page's heading «Küsi andmetelt», read only by a screen reader before, is shown instead.

- **The address stays** `/statistika/kusi/`, so links and saved conversations work as before.
- **The hook moved.** `app.core.extensions` offers a menu link in place of the Statistika tab, which had no other user.
  The core still imports nothing of the module.
- **Cost.** Every full page now asks `may_ask` for a signed-in person: one or two small reads while the module is on,
  none while it is off.
- **On a phone** the links stand closer together, so all six hold one line at 393 points; a narrower one takes two.
