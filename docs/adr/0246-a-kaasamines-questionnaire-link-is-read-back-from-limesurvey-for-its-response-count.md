# 0246 — A Kaasamine's questionnaire link is read back from LimeSurvey for its response count

Date: 2026-12-07 · Status: **Proposed** (owner's request of 7.12.2026; the owner chose «another user» for the
credentials: a dedicated LimeSurvey user with statistics rights only). One additive migration (a table and a label).
No database-role change. The feature is **off until the host secrets are set**; the owner sets them, never in chat.

Builds on 0027 (vendors are not in the schema; the `Smaily` and `Alchemer` links are pointers), 0074 §5 (`Vastuseid`
is what a person counted) and 0127.

## 1. What the owner asked

Koda moved its questionnaires to LimeSurvey. A lawyer pastes the questionnaire's address in the `Kaasamine`
form; the application should read how many have answered, and keep the direct link. The field «Alchemer link» is
renamed **«Küsimustiku link»**, and the chronology link reads «Küsimustik». The column keeps its name
(`alchemer_url`): the rename is the label only, so no data moves.

## 2. What is read, and from where

* The survey id is read from the address (`https://koda.limesurvey.net/383166?newtest=Y`, `…/index.php/383166`,
  `…/sid/383166`). An address on any other host, `http`, or with embedded credentials is not read.
* LimeSurvey's RemoteControl 2 (JSON-RPC) is called as `get_session_key`, `get_summary` (completed and incomplete
  responses) and `release_session_key`, in one session that is always released. The interface must be switched
  on in LimeSurvey's global settings. It signs in with a username and password; LimeSurvey has no API key for it.
* **Only the survey id leaves the application.** No Teema text, title, person or other data is sent. The host
  must be on `LIMESURVEY_HOSTS` (default `koda.limesurvey.net`).

## 3. The credentials

A dedicated LimeSurvey user with **statistics rights on the surveys only**, so a stolen copy can read counts and
nothing else, and can be revoked on its own. The username and password live only in the host's environment
(`JURISTID_LIMESURVEY_USER`, `JURISTID_LIMESURVEY_PASSWORD`): not in the repository, the database, a log or a chat.
Within the host the two lines go in **`config/register-watch.env`** (root, mode 0600, in the 0700 config directory),
the file the nightly cycle hands only to its own `docker exec` steps, and **not** in `juristid.env`, which every
long-running container (web, the MCP services, the parsers) receives. The command's output, its outcome line and
the stored error are fixed Estonian sentences, never an exception's own text or LimeSurvey's answer, so neither
the user name nor the password can reach `survey-stats.log` (tests pin this for a network error carrying the
request body, an error answer echoing the credentials and an unreadable answer).
Unset means the feature is off and nothing is requested. The owner's own LimeSurvey login is not used.

## 4. Where the figure lives

`EngagementSurveyStat`, one row per `Kaasamine`: survey id, completed, incomplete, when it was read, and a safe
one-line error. It is **kept apart from `Vastuseid`**, which stays what a person counted; the chronology says
«Küsimustikus N vastust, seisuga …» beside it. A failed read keeps the last good count and records that it failed.
Nothing here is edited by a person and nothing is derived from it (no rate).

## 5. How it runs

`manage.py fetch_survey_stats` (a dry run with `--dry-run`: it lists the surveys and asks nothing). It is
bounded (200 surveys, one second apart) and does nothing while the secrets are unset. It runs in the nightly cycle as its own step, **`survey-stats`**, after `ecb-fx` in the same lane
(`fetch_survey_stats --outcome-json`; budget 18 minutes, finish by 03:00 Tallinn plus the lane's start). The
command ends with one machine line (`OFF` when the host has no LimeSurvey user, `NONE` with no questionnaire link,
`OK`, `PARTIAL`, `FAILED`); the cycle reads that line, not the exit code, so an unconfigured host is a deliberate
skip and never a red night, a LimeSurvey outage is its own FAILED step and stops nothing else, and the step is a
`NEW_STEPS` member (a night before its first record does not count it missing). The host script is a host file:
the kit that ships this installs it and the host's cron is untouched. Pause one night with
`touch $APPDATA/nightly/PAUSED-survey-stats`; its log is `$APPDATA/survey-stats.log`.

## 6. Considered and not done

* **The owner's own admin credentials.** Works, but the host would then hold a login that can change or delete
  every survey and response, and a password change would silently break the stats.
* **Per-survey API keys.** LimeSurvey's RemoteControl has none.
* **Writing the count into `Vastuseid`.** It would overwrite what a person wrote and blur «counted» with «reported».
