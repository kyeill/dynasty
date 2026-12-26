# dynasty-ranks

Blends dynasty ranking sources into one board per sport, keyed to the exact
player names used by a chosen **naming authority**, with position and a
"current" consensus rank appended — replacing the copy-paste-into-Sheets step.

```bash
python rankings.py --sport nba
python rankings.py --sport all --cache
python rankings.py --sport nfl --weights fp_dynasty=0.5,fantasycalc=0.5
python rankings.py --sport nba --missing drop
python rankings.py --sport nba --cache --inspect
```

Outputs land in `output/` as `combined_rankings_<sport>.csv` and
`unmatched_<sport>.csv`.

## No pandas, deliberately

On 2026-08-22 Windows **Smart App Control** started blocking numpy's ARM64
binaries, and since pandas imports numpy at load time, every script in the
project stopped running. Nothing local had changed — SAC allows unsigned code
that has earned cloud *reputation*, and numpy-on-Windows-ARM64 is niche enough
never to have had any. (`lxml` is unsigned too and was fine.)

So the project was rebuilt on the standard library plus `requests`, `lxml` and
`openpyxl`, none of which SAC objects to:

| Was | Now |
|---|---|
| `pd.read_csv` / `to_csv` | `common.read_csv` / `write_csv` (stdlib `csv`) |
| `pd.read_html` | `common.html_tables` (lxml) |
| `pd.read_excel` | `openpyxl` |
| `DataFrame` | `list[dict]`; indexed tables are `dict[key, row]` |

The rebuild was verified against the pandas-era baselines: identical boards for
all three sports, the only differences being the intended first-name
expansions. **Don't reintroduce pandas** — it would put the project back at the
mercy of a reputation score nobody controls.

## Why one folder for three sports

The sources differ wildly; the *pipeline* is identical. Fetching, name
matching, blending, the degraded-source guards and the output writing are all
sport-agnostic, and the name matching in particular keeps needing fixes — five
so far, every one of them applying to all three sports. Three copies would
drift apart silently.

| File | What's in it |
|---|---|
| `rankings.py` | Entry point, per-sport dispatch, guards, output |
| `common.py` | Fetch/cache, name keys + resolver, blending, Yahoo + FantasyPros readers |
| `sources_<sport>.py` | Everything specific to one sport |
| `config/<sport>.json` | URLs, weights, cache lifetimes, sanity floors |
| `imports/<sport>/` | Manually-exported CSVs (nothing uses this now) |
| `output/` | The boards |

Each `sources_<sport>.py` provides three functions:

```python
rank_sources()   -> {name: DataFrame}   the lists that get blended
name_authority() -> DataFrame           AUTHORITY for player name + position
current_rank()   -> DataFrame           an extra column, never part of the ordering
```

Adding a sport means writing one module and one config. Nothing else changes.

## The sports

| | NBA | NFL | MLB |
|---|---|---|---|
| Blended | Hashtag dynasty 0.67 / keeper 0.33 | FantasyPros dynasty SF 0.67 / FantasyCalc 0.33 | HarryKnowsBall 1.0 |
| Names | Yahoo league 667 | Yahoo league 101 (offense) | Fantrax league (JSON API) |
| Current | FantasyPros points-Yahoo | FantasyPros half-PPR (superflex Jan–Sep, one-QB Oct–Dec) | FantasyPros Roto |

The Yahoo and Fantrax leagues are **arbitrary public leagues**, used only as a
source of canonical names and positions. No rosters, no ownership, and their
scoring format is irrelevant.

## Rosters

```bash
python rosters.py --sport mlb
python rosters.py --sport all --cache
```

Reads a **Google Sheet** — one tab per sport, plus `Mapping` and `Overrides` —
and writes `output/rosters_<sport>.csv`:

```csv
player,fantasy_team
Shohei Ohtani,Jonathan (4)
Bobby Witt Jr.,Tommy (1)
```

The sheet is shared "anyone with the link can view", so each tab is fetchable
as CSV with no credentials — which is what lets GitHub Actions read it. Paste
each site's roster page in exactly as it comes; the shape is *detected* rather
than configured, so the Fantrax export and the two Yahoo pastes all work
through one path.

`player` is the naming authority's spelling, so it joins straight onto
`combined_rankings_<sport>.csv`. `fantasy_team` is your own code from the
Mapping tab, so one owner reads the same across all three sports and a renamed
fantasy team doesn't look like every player on it being traded at once.

A player the authority doesn't recognise is **kept**, using the site's own
spelling, and reported separately — the roster and the authority come from the
same site, so dropping him would quietly shrink a real roster.

Local files under `rosters/<sport>/` still work as a fallback if `sheet_id` is
removed from a config, but nothing uses that path now.

**Matching is id-first where the export carries ids.** Fantrax exports wrap them
in asterisks (`*05ucd*`) and they're the same global player ids the API
returns, so they're exact where names aren't — 666 of 669 rows on the current
MLB roster resolve by id, including the sixteen whose names are ambiguous in
the pool. Names are the fallback.

Which columns to read is per sport in `config/<sport>.json`:

```json
"rosters": { "id_col": "ID", "player_col": "Player", "team_col": "Status" }
```

For a Fantrax league export, `Status` holds the fantasy team abbreviation.
`Roster Status` is the Active/Reserve/Minors state — not what you want.

**Yahoo pastes (XLSX)** need no config — `roster_readers.py` works them out.
Each team block starts with a `Pos` header and the team name is the cell above
it. NBA pastes stack vertically in one column; NFL pastes use two.

### Undecorating names without a suffix list

Yahoo welds UI text onto player names, and for names it *abbreviates* there is
no clean copy anywhere — `G. AntetokounmpoINJPlayer Note` is the only version
on the page.

Stripping known suffixes is a losing game. The two current files alone contain
**270 distinct suffix combinations**, built from `INJ` / `GTD` / `NA` / `Q` /
`Video Forecast` / three spellings of "Player Note" / a trailing `TEAM - POS` —
and Yahoo can add a flag whenever it likes.

So the primary path inverts it: `known_prefix()` asks **which real player name
this cell starts with**, using the naming authority we already load. New
decoration costs nothing, because it's never enumerated. The character after
the match must not be lower-case, so `Jalen Green` can't be pulled out of
`Jalen Greenwood`, and the longest match wins.

`strip_decoration()` survives as a fallback for players absent from the
authority. It carries one trap worth remembering: the `TEAM - POS` pattern must
require spaces around the hyphen *and* an upper-case position, or
`N. Alexander-Walker` ends in something that looks exactly like it
(`der-Walker`) and gets truncated to `N. Alexan`.

### Positions survive the overrides pass

`apply_overrides` used to rebuild every row as `{player, fantasy_team}`, which
silently discarded `roster_pos` -- the position read from Kyle's own sheet. It
went unnoticed for a month because the naming authority supplied a position
too and masked the loss. When Fantrax shrank its pool at season's end and
stopped listing those players, 58 rostered MLB players went positionless with
no change having been made anywhere.

It now carries whole rows through. A player added by hand on the Overrides tab
still has no position -- there is no roster row to take one from -- and the run
warns with the count, so a blank position is never just silence.

Roster-sourced positions go through the sport's own `clean_positions` where it
defines one, so MLB strips `INF` from them exactly as it does the authority's.
Otherwise the roster path would be the one place `INF` still showed.

### MLB position rules

Both run in `clean_positions`, so the authority's positions and the roster's
get the same treatment.

- **`INF` always goes.** A catch-all that rides alongside the real position and
  is never the answer by itself.
- **`UT` goes unless it is the only position, or the only non-pitching one.**
  Beside `1B` it is noise -- a first baseman is obviously startable at utility
  -- but alone it is the whole answer, and beside `SP`/`RP` it says the player
  also hits, which for Ohtani (`UT,SP`) is the entire point. Pitching slots do
  not count as "a real position" in that test, which is what keeps the Ohtani
  case working while `1B,UT,SP` still loses the `UT`.

### Overrides run BEFORE the name expansion

Order matters here and the failure is silent. An override is matched by name
against the parsed rows, so both sides must spell a player identically. The
expansion (`K. Caldwell-Pope` -> `Kentavious Caldwell-Pope`) used to run first,
so an override resolving to the authority's abbreviated spelling could not find
the already-expanded row, and **added a second copy under the old owner instead
of moving the player**. Two rows, one man, both published -- and the give-away
was an abbreviated name appearing on a board where expansion is supposed to
have removed them all.

So: resolve and apply overrides against authority spellings, expand once
afterwards, then deduplicate. Expanding earlier means the two sides disagree;
expanding later than the dedup means duplicates survive it.

### Keeping rosters current out of season

Yahoo leagues go dormant, so from roughly January the NFL pages stop reflecting
reality — but teams keep trading. Editing `output/rosters_<sport>.csv` is no
good; it's regenerated on every run.

Manual edits live in the **`Overrides` tab** of the roster Sheet and are
re-applied on top of the parsed roster every run:

| sport | player | fantasy_team |
|---|---|---|
| nfl | Josh Allen | Tommy (1) |
| nfl | Bo Nix | |

Fill `fantasy_team` to move or add; leave it blank to drop. One tab covers all
three sports — rows are filtered by the `sport` column.

It has to live in the Sheet rather than a file: `rosters/` is gitignored, so
GitHub Actions would never see it. That gap made the feature dead on arrival
when the pipeline moved to the cloud, and it would only have surfaced in
January when a trade failed to stick.

Names go through the same matcher, so `josh jacobs` resolves. A name matching
nothing is still added, but prints a **WARNING**, because that's exactly what a
typo looks like. Every edit is reported as it's applied:

```
[manual]  3 override(s)
          moved 'Josh Allen' Tommy (1) -> Blake (2)
          dropped 'Bo Nix' from Kevin (5)
          moved 'Josh Jacobs' ... (matched 'josh jacobs')
```

**Traded twice? Add two rows.** They apply top to bottom and the last wins, so
append as trades happen rather than hunting for a row to edit — just never
re-sort the tab, because order is what makes the sequence work. Clear the tab
when a fresh export already reflects those trades; a stale override can undo a
newer one.

When a fresh export lands, the run warns that it's newer than the overrides —
edits already baked into the new export are redundant, and a stale one can
quietly undo a newer trade.

### When a file can't be parsed

An outright failure is easy — no `Pos` headers means zero players and a hard
exit. The real risk is a parse that half-works and produces a plausible-looking
file, so `validate()` checks for that specifically:

| Symptom | What it usually means |
|---|---|
| A team over the cap (35 NBA/NFL, 70 MLB) | Block boundaries merged |
| Fewer than 2 teams | Only part of the league pasted |
| Teams under 5 players | Boundaries fragmented |
| Names still carrying `Player Note`, ` - `, etc. | Undecorating failed |
| Blank names, duplicate player/team rows | Structural damage |

Each prints a `[warn]` naming the offending teams. A clean run prints none of
them, so silence is meaningful.

Unresolvable players are always listed by name at the end rather than dropped
silently.

Players on the roster but absent from the board are simply unranked by the
dynasty source — expected for deep prospects and fringe relievers. A handful
are missing from the *naming authority* instead, because those public leagues
carry a narrower player pool than yours, and can drop a player they used to
carry. **All three sports now backfill that gap from the roster** — see below.

### A rostered player the authority doesn't list is added, not borrowed

The naming authority *is* the pool, so a rostered player it omits does not
exist as far as the pipeline is concerned — and a player who does not exist
falls through to being matched by **name**, onto whoever else carries it. Kyle
rosters Luis Hernandez, a Giants SS. The pool has a different Luis Hernandez
(PHI, C, a free agent) and nobody else. His roster row bound to the catcher,
and so did the shortstop's HKB ranking: one board row carrying a prospect's
rank with a stranger's team and position, and nothing anywhere said so.

The same gap hid two more. Angeibel Gomez and Francisco Renteria were ranked
412th and 521st by HKB, but with no authority row to land on, those ranks went
nowhere and both were appended to the foot of the board as unranked.

`sources_mlb._absent_from_pool` adds them from the roster sheet, which carries
everything an authority row needs: Fantrax's own id, name, club and position.
Two Luis Hernandezes make the name ambiguous, which is the point —
`prepare_authority` splits them by team and the resolver picks on team, so
HKB's SF row reaches the SF player.

**NFL and NBA have the same hole and a different shape of roster**, so
`roster_readers.absent_from_paste` does the same job from a Yahoo paste. The
`TEAM - POS` anchor under each name carries both halves, which is everything an
authority row needs, and no player id is wanted: ids matter for joining a
*roster* row, and these are names the list does not hold twice. **Both sports
currently add nobody**, which is the right answer and the one the log should
give. It is there because the MLB version was not hypothetical — it fixed three
real players — and the Yahoo pools shrink at season's end exactly as Fantrax's
does.

#### A `--cache` run looks exactly like a source going dark

This machinery was built on a misdiagnosis, which is worth recording because
the trap will come back. Travis Hunter appeared to have been dropped from
Yahoo's offence-only pool: `rosters.py` reported him unresolved, he fell to the
foot of the board as an unranked append, and `unmatched_nfl.csv` recommended an
alias that could not have helped. Every symptom of a source quietly losing a
player.

He had not been dropped. `--cache` was in play, and `Fetcher._fresh` returns
**true for any cached file regardless of age** when `use_cache` is set — that
is the point of the flag. The Yahoo pages on disk predated him. The same run
also reported FantasyPros' dynasty list as 22 days old and down to 371 players
when it was a day old with 538, because that page was cached from 2026-10-09.

So: a cached run can measure nothing about freshness, and anything it says
about a source going dark is suspect. Re-check live before believing it. The
committed board is the better witness — it said #161 with a value of 11.1 all
along, and disagreeing with a cached local run is exactly what it should do.

Both stand down when the authority is below its own `sanity_floor` — then it is
broken rather than incomplete, `guard_source` is about to fall back to the
last-good copy, and topping it up from the roster would only mask that.

## A source can be stood down without being deleted

`enabled: false` on a source in `config/<sport>.json` takes it out of the run:
not fetched, no status row, no staleness check, no board column. The reader
stays in `sources_<sport>.py` and stays listed in its `READERS` map, so
reviving it is one word in the config.

That is where `ktc` now sits. The alternative -- deleting the reader -- throws
away a working parser for a source that may well come back, and leaves nothing
to explain why the column vanished. `check_health` reads the same flag, so a
column that disappears because its source was switched off is reported as
expected rather than as damage. Without that, retiring a source turns the build
red for exactly one run, and a red build that means nothing is how a red build
that means something gets ignored.

## FantasyCalc: a JSON API, and a format parameter worth distrusting

`fantasycalc` replaced KTC on 2026-12-08. The page at `/dynasty-rankings`
renders client-side and holds no data, so the reader calls the API the page
itself calls:

    https://api.fantasycalc.com/values/current?isDynasty=true&numQbs=2&numTeams=10&ppr=0.5

No key, no session, no version token -- which is the whole reason it was chosen
over fighting KTC's gate. Expect ~396 usable players: 420 entries, 24 of them
draft picks arriving as position `PICK`, which fall out through
`REAL_POSITIONS` with the kickers and defences.

`numQbs=2` is the parameter that matters, and the one not to take on trust: a
quietly-1QB board would read as perfectly healthy -- right row count, right
names, plausible order -- while demoting every quarterback this superflex
league values most. It is the same trap the FantasyPros `expect` guard exists
for, so it gets the same treatment, measured rather than assumed:
`expect_qbs_in_top_15` asserts that quarterbacks crowd the top. In superflex
they land at 3, 6, 7, 11, 14; in a 1QB board the first is around 15 and the
rest far below.

`numTeams` and `ppr` are set to the league's 10-team half-PPR for honesty, not
because the values turn on them -- nothing moves more than 7 places across
10/12/14 teams or 0/0.5/1 PPR.

### A source with no publish date is watched by its own content

FantasyCalc sends no `Last-Modified` and carries no timestamp, so
`published_stale_days` has nothing to read. `content_stale_days: 5` watches the
payload instead: `guard_source` fingerprints the rows, remembers in a
`.changed` sidecar when the fingerprint last moved, and fails the source if the
numbers have not changed in that long.

This catches the case neither other guard can see -- a source that answers
happily forever with data that stopped being updated. A row-count floor cannot
see it, and a self-reported date is exactly what misled us about KTC: that page
stayed "healthy" and well-formed while serving an empty array. Content cannot
lie about whether it moved.

Sources that legitimately sit still simply do not opt in, which is why every
MLB list is left at 0 -- they freeze from October to March by design.

## KeepTradeCut: dormant since 2026-12-08

**The board is no longer readable.** On 2026-11-23 KTC moved its data out of
the page for the second time. The HTML now ships a literal `playersArray = []`
plus a 500-entry list of player *ids*, and fetches the real board after load
from `/dynasty-rankings/player-pool?v=<version>&sr=<schema>`, stamped with an
`X-KTC-Players-Version` header and gated to same-origin credentialed requests.
An ordinary request gets **403**. The page itself is fine; it is specifically
automated reading that closed.

The last good pull was 2026-11-23 17:58 UTC, 464 rows. Every run after it
returned zero, the fallback carried the board for 15 days, and the health check
went red on 2026-12-07 when the copy crossed `stale_fail_days`. That delay is
the design working, not a bug -- but it means the failure started two weeks
before the first red build.

Two lessons kept from it:

**An empty list is not a board.** The reader treated `[]` as a successful read,
so `_ktc_players` returned it, no warning printed, and 26 consecutive runs
reported only `live pull had 0` -- while the actual news was that the board had
left the page. Falsy now means not-found, and the warning names the endpoint.

**The `#ktc-players` lesson, from the first move.** On 2026-09-08 KTC moved the
board out of an inline `var playersArray = [...]` into its own
`<script type="application/json" id="ktc-players">` block. The old reader found
the text `playersArray` and decoded the next `[` after it -- which, after the
move, was `var oneQBPlayers = [...]`, a three-player start/sit widget. KTC went
from 464 players to 2 while the page was perfectly healthy. The floor caught it
and the board ran on its last-good copy for eight days, so nothing broke
visibly -- but only the floor stood between that and a two-player column. The
reader takes the element by id, and only falls back to the inline form when the
`[` belongs to `playersArray =` itself.

## PitcherList: take the newest post that PARSES

`sp_rank` and `rp_rank` come from weekly PitcherList posts found through a
WordPress category feed, so each week is a new URL. Do **not** take item 1.

The category carries whatever the site files under it, and the weekly ranking
is not guaranteed to be the newest thing in it. On 2026-09-01 PitcherList
published a one-off playoff schedule guide with no rank column; it took the top
slot, and `sp_rank` went from 99 players to **zero** while the feed itself was
working perfectly. The reader now walks the five most recent posts and uses the
first one that yields a ranking table, reporting the ones it skipped.

Both columns now appear in `_source_status_<sport>.csv` with the post date and
its age, so a weekly ranking that stops being weekly is visible in the Sheet.

**`sp_rank` ends its season in August** (`months: [5,6,7,8]`). PitcherList
stopped publishing the weekly Top-100 SP after 2026-08-25 and pivoted to
playoff content, so the column would otherwise carry an August ranking that
still looked current. `rp_rank` ends in September for the same reason -- its last post was 2026-09-22, and the regular season it covers is over. An
off-season column writes a status row reading `out of season` with no stale
flag -- a column switched off deliberately is closed, not stale, and calling it
stale would raise an alarm every morning about a decision already taken.
They are still not blended and still have no last-good fallback -- they are
reference columns, and an empty one is only ever a missing column.

## FantasyPros: the slug lies, check the metadata

`ecrData` carries its own description of what the page is -- `position_id`
(**OP** is superflex, **ALL** is one-QB) and `ranking_type_name` (`ros`,
`weekly`, `dynasty`). Trust that, never the URL.

Checked on 2026-10-09, every `ros-` URL returns `position_id: ALL` whatever the
slug says: `ros-half-point-ppr-superflex.php` is the overall list byte for
byte, with Josh Allen 24th. Only weekly and dynasty pages offer `OP`.

**So there is no free rest-of-season superflex list**, and NFL `current_rank`
is one-QB from October. Quarterbacks read low in it for the rest of the year.
That is a known trade: the alternative, the weekly superflex page, drops
everyone on bye -- 98 players missing in week 5, including A.J. Brown and Lamar
Jackson. `current_rank` is a reference column and never touches the ordering.

Each window carries an `expect` block, and `fantasypros()` warns when the page
disagrees with it. So does the NFL dynasty source — it had been unguarded,
being configured by URL rather than by a window, so a silent swap to a 1QB or
redraft list would have sailed straight through the one source that carries
two-thirds of the blend. The blended sources are both genuinely superflex
(`dynasty-superflex.php`, and KTC's `superflexValues`).

### A page can answer and still be old

`ecrData` also says when the page last republished, and nothing used to read
it. `guard_source` watches whether the **fetch** worked, not whether the
content moved, so a source can return HTTP 200, clear its row floor and hand
back three-week-old numbers every morning for a month.

`last_updated_ts` is a unix timestamp and so unambiguous; `last_updated` is
`"10/08"` with no year, kept only as a fallback. ecrData's own `year` is no
help — it is the *season's* year, and says the wrong thing across the turn of
one.

The date lands in the `note` column of the status file for every FantasyPros
source, and past `published_stale_days` (14) a **blended** source is marked
stale, which makes `check_health` fail the run.

**Only blended sources are flagged.** `current_rank` is a reference column that
never touches the ordering, and the page behind it legitimately stops: the MLB
rest-of-season list froze on 2026-09-07 because the season ended. Flagging that
would turn the build red every morning from October to March over a fact nobody
can act on — which is the alarm-fatigue this whole file is written against.
`check_regression` leaves the column out for the same reason. The date still
reaches the Sheet, which is where an abandoned reference column should be
noticed instead.

## Two schedules that must stay in order

The build runs in Actions; the Sheet imports the result on its own Apps Script
trigger. **Neither knows the other exists**, and if the import runs first it
copies yesterday's files -- successfully, with every status row green.

That is exactly what happened: since ~2026-09-25 GitHub has delivered this
account's scheduled runs four to five hours late, so a build meant for 7am ET
landed between 11:00 and 15:30, after the 9am import. The Sheet showed
yesterday's numbers for weeks with nothing anywhere reporting a problem.

Both halves are set against that delay:

- **Three builds a day, at 6am, 2pm and 6pm Eastern** (his call, 2026-12-25:
  most of his roster changes are made between 8am and 1pm;
  `output/_last_slot.txt`). One per day was not enough: anything pasted into the
  sheet later that morning was skipped with "already refreshed" and waited until
  the next day.
- **Imports half an hour behind each** (`createDailyTrigger`): 6:30am, 2:30pm,
  6:30pm. A build that lands late is picked up by the next import.
- **Each slot is asked for several times**, hours early and at its honest time,
  as GitHub was four to five hours late in September and about seven in
  December. The gate takes the first to land in a slot and rejects anything
  before **6am**. For builds on the minute, cron-job.org can call the workflow
  (`workflow_dispatch`), as it does for his other apps; then the crons are a backup.

The league app (multi-dynasty-league) reads `output/` every hour.

The floor is a floor, not a window: the old "must be exactly 7am" gate threw
away every late run and meant the schedule never fired at all. It exists only
because the sources update through the morning -- a 2am build would mark the
day done with yesterday's numbers and no later slot would correct it.

**When the Sheet looks a day stale, compare the trigger hour against the real
run times in the Actions tab before suspecting the parsers.**

## How a failure reaches you

The pipeline has exactly one push notification: GitHub emails on a failed
workflow run. Everything else is written to a file or a tab and is seen only if
someone looks. So `check_health.py` deliberately fails the run on the two
things that never happen legitimately:

- a source stuck on its last-good copy for **14+ days** (`stale_fail_days`)
- a board **collapsing** -- under 80% of yesterday's rows, or a column going
  from over half populated to under a fifth

The column rule has one exception. The reference columns (`current_rank`,
`current_value`, the extra ranks) never order the board, and they thin out
legitimately when a source rolls its list to next season: on 2026-12-11
FantasyPros' MLB list went from 1,605 players to 305 and `current_rank` from 66%
to 17% populated. So a reference column thinning is reported and the run stays
green. It still fails below 5% (`REFERENCE_DEAD`), which is what a broken URL
looks like.

It runs before the commit, so `git show HEAD:` is still yesterday's board, and
failing does **not** stop the commit: a degraded board is still worth
publishing, it just should not be published quietly.

It is deliberately not a general diff. The board changes every day, so anything
reporting ordinary movement would fire constantly and be ignored within a week
-- and an ignored alarm buries the real one. `check_regression.py` remains the
tool for "what moved"; this is only for "something is broken".

The Sheet's `Source Status` tab opens with the **last refreshed** date, which
is the only signal that catches the pipeline stopping entirely. Every other
signal reports on a run that happened.

## When a source goes dark

Hashtag's keeper page went from 760 rows to zero on 2026-08-26 -- HTTP 200 the
whole time, just with the table gone. That took the NBA board down for days.

Every source now passes through `guard_source()`. A pull at or above the config
floor is banked to `lastgood/<sport>_<source>.csv`; one below it falls back to
the banked copy, and the board is built rather than lost. Never silently: the
fallback prints, and `output/_source_status_<sport>.csv` carries it to a Sheet
tab, because stale data blended into a fresh board is the quiet-wrong-answer
case.

When a source comes back, the run says so: `[RECOVERED]` with how long it was
gone, and a matching note in the status file. Recovery used to be silent -- the
`[STALE]` line simply stopped appearing -- and that is the moment worth seeing,
because it is when a board stops being partly historical.

The banked date lives in a `.banked` sidecar, **not** in the file's mtime.
Actions clones fresh every run, so checkout stamps every file with the current
time and a copy banked three weeks ago would report as 0.0 days old -- exactly
the reading the 14-day staleness warning exists to catch.

## prospect_rank (MLB)

A second ranking over the same board, restricted to players still in the minors
— "who is the best prospect here", which `combined_rank` cannot answer because
established major leaguers sit above them. Dense 1..N in `combined_rank` order,
627 players currently.

Which rungs count is config, not code:

```json
"prospect_rank": { "levels": ["ROK", "A", "A+", "AA", "AAA"] }
```

Two things worth knowing:

- **HKB spells its levels differently** — `LOW_A`, `HIGH_A`, `ROOKIE_BALL` — and
  `_HKB_LEVELS` relabels them to the way they are said out loud. An unmapped
  rung passes through unchanged so it shows up in the `level` column rather
  than quietly dropping a player out of the prospect list.
- **It is NOT HKB's own `prospectRank`.** That field counts 691 players as
  prospects including ones already in the majors, so it answers a different
  question.

An unknown level leaves `prospect_rank` blank rather than sorting last: a
player with no level is one no ranking source placed, so ranking him worst
would assert something nobody measured.

HKB's `fypd` flag is deliberately unused. It marks the *previous* year's draft
class -- in August 2026 it holds the 2025 picks (Willits, Holliday, Anderson),
who by then have a full professional season behind them and belong in the
ranking like anyone else.

A rostered player is only appended when the board does not already hold
**enough players of that name**. Counting beats matching here: an earlier
version keyed on (name, team) and re-resolved the name to get the team, but the
resolver refuses an ambiguous name by design, so for exactly the duplicated
names that mattered it returned nothing, the team came out blank, and the pair
never matched the board's -- appending a second copy of a ranked player.
Fourteen of twenty-two MLB appends were phantoms.

Appended rows take their **position from the roster** rather than the
authority. For a player the authority never heard of, his roster row is the
only place a position for him exists.

The append also strips the previous run's appends before recomputing. Normally
`rankings.py` has just rewritten the board, but running `rosters.py` twice
alone used to keep the old rows and then count them as already-on-the-board, so
stale appends outlived the fix meant to remove them.

**Rostered players who never resolved** get their `level` from HKB by name, but
only for a name **no ranked player already holds**. These rows are
disproportionately the obscure half of a shared name -- the famous half
resolved and got ranked -- so a plain name join labelled the minor-league Jose
Ramirez, Edwin Diaz and Will Smith "MLB", their namesakes' level. They still
get no `prospect_rank`: it comes from `combined_rank`, and theirs is the bottom
of the board.

## Rostered but unranked

Someone can be owned in the league while no ranking source covers him -- a deep
prospect, a recent call-up. Those players are appended to the **bottom** of the
board with `sources_matched = 0` and a **blank** `value` -- blank rather than 0
so they read as "not valued" rather than "valued at nothing" -- and the board
never silently disagrees with the roster.

They are **derived from the roster on every run**, not added permanently. Drop a
player and he simply stops being appended -- there is no list to maintain and
nothing to clean up.

Matched on name **and** team, never name alone: MLB has 152 duplicated names in
the pool, so Fernando Cruz is both a Yankees reliever and a Cubs shortstop.
Keying on name alone skipped 15 real players who happened to share one.

## The blend

`blended_score = Σ(weight × rank) / Σ(weight)`, sorted ascending. Lower is
better. Weights are renormalized, so `0.67/0.33` and `2/1` are the same thing.
Ties break toward the player confirmed by more sources.

`missing_policy` decides what happens when a player is in one source but not
another:

- **`penalty`** (default) — a missing rank counts as *last place in that source + 1*.
- **`drop`** — only rank players present in every source.
- **`renormalize`** — average whichever sources have him, rescaling the weights.

`sources_matched` counts sources that *actually listed* the player — under
`penalty` every source contributes a number, so it is deliberately not derived
from the scoring inputs.

## Value

Every board carries a `value` column: **100 for the best player, 0 at
replacement level**, on a scale where addition is meaningful.

```
value(r) = 100 × (r^-a − R^-a) / (1 − R^-a)
```

**`R` is the replacement rank** — the last rostered player in the league, taken
from the parsed rosters (NBA 337, NFL 303, MLB 667). That zero point is what
makes the numbers add up honestly: two players worth 20 really do represent 40
of surplus over what you could have for free. Without it, stacking enough bench
players would "equal" a star, which is nonsense.

**`a` is top-heaviness**, and it isn't set directly. It's solved from
`top_20_ratio` — how many top-20 players the #1 player is worth, currently
**2.1** — so the shape stays honest if roster sizes change, and all three
sports agree at the anchor despite very different depths. Both live in
`config/<sport>.json` under `value`.

| Rank | NBA | NFL | MLB |
|---|---|---|---|
| 1 | 100 | 100 | 100 |
| 10 | 60 | 60 | 59 |
| 20 | 48 | 48 | 48 |
| 50 | 32 | 32 | 34 |
| 100 | 20 | 19 | 24 |
| 300 | 2 | 0 | 10 |

They agree through the top ~50 and diverge only in the deep tail, which is
correct rather than a flaw: MLB rosters 667 players, so its #300 is genuinely
worth something, while NFL's #300 is replacement level.

Sanity check — a 40 plus a 20 lands on a 60:

```
LaMelo Ball (40.1) + Joel Embiid (20.1) = 60.2  ~  Jayson Tatum (59.6)
```

`current_value` applies the same curve to `current_rank`, so the gap between
the two columns is a buy-low / sell-high signal. Cooper Flagg is 71.6 dynasty
against 31.0 current; Jokić is 75.5 against 100.

**Consolidation:** the stored values are deliberately pure and additive. If you
want the roster-spot cost that real markets price in, apply it when comparing
*packages* — around 2 points per extra player received — rather than baking it
into per-player values.

## Name matching

Every source is rewritten onto the authority's keys before anything is joined,
so one player has one identity. Three passes, each firing only when the one
before missed:

1. **Exact**, on a normalized key — folds accents (`Jokić` → `jokic`), strips
   punctuation (`P.J.` → `pj`), hyphens → spaces, drops `Jr/Sr/II/III/IV`.
2. **First-initial** — `giannis antetokounmpo` → `g antetokounmpo`. Yahoo
   shortens the first name when two players share a surname
   (`G. Antetokounmpo`, `N. Alexander-Walker`) and uses nicknames
   (`Alex Sarr`, `Nic Claxton`). None of those can match on the full name.
   One first name must also begin the other, or it is two people: until
   2026-12-23 Braelon Allen's rankings could land on Brandon Allen, and
   Danny Green's Hashtag Keeper rank did lift Draymond Green 70 places.
3. **Space-less** — `joshallen` → `josh allen`. Found in DLF's ADP export,
   which wrote the #1 overall player as `JoshAllen` with no space. That source
   is gone, but exported CSVs do this often enough to keep the pass.

A pass only counts when it lands on **exactly one** player — OKC rosters both
Jalen and Jaylin Williams, and guessing is worse than reporting the miss.

### Yahoo's list can come back short

It is read 25 names at a time, and its order can move while it is being read, so
a weekly read can skip people. The NFL one of 2026-12-21 had 1,068 names; two
days later there were 1,108. Whoever is not on it cannot be ranked. So
`keep_vanished` (NFL and NBA) keeps anyone who was on the last list
(`lastgood/<sport>_authority.csv`) for 21 days after he disappears; the `gone`
column there is the day he was first missed. The run prints who was kept.

### Names don't identify players (mostly a baseball problem)

Fantrax's MLB pool has **152 duplicated names in 9,926** — there are three Jose
Ramirezes (CLE 3B, DET OF, DET RP). Collapsing them would quietly bind a star's
ranking to a middle reliever.

So the authority is indexed by a **uid**: the plain name key when unique, else
`name|team`, else `name|team|pos`. Sources pass their own team *and position*
through, and both are tried in that order. When a name is still ambiguous, the
match is *refused and reported* rather than guessed.

Position is not redundant with team — it rescues two distinct cases:

- **Team can't possibly settle it.** Both Jared Joneses are on PIT, one an SP
  and one a 1B.
- **The authority's team is stale.** Edwin Diaz was traded to LAD; the pool
  still lists him on NYM, so his team matches *neither* candidate. Position
  (RP vs SS) does.

Adding the position pass recovered 14 MLB players who were being silently
dropped as unresolvable.

**A traded player's team may be slash-joined** on the authority side — Fantrax
writes `ATH/SD` for Mason Miller while every other source says `SD`. Team
comparison splits on `/` and tests membership. Before that fix the resolver saw
two Mason Millers, couldn't separate them, and correctly refused to guess —
silently dropping the #1 reliever off the board.

Fantrax's `scorerId` is stored but is **not** the cross-source key it looks
like — no other source carries it. It tells same-named Fantrax players apart;
the join itself still runs on name + team.

Normalization is only ever used for *matching*. Display names come from the
authority verbatim, so `Dončić`, `Şengün` and `Niederhäuser` keep their
diacritics. CSVs are UTF-8 with BOM so Excel doesn't mangle them.

### A shared name gets its club appended — but only when both are on a tab

Distinct uids were never enough, because the Sheet joins the Rankings and
Rosters tabs **by name**. A lookup for `Max Muncy` found whichever of the two
came first — so the Dodgers third baseman someone actually rosters was showing
the Athletics infielder's rank, position and value.

The label is the club: `Max Muncy (LAD)`, `Max Muncy (ATH)`. Where the club
doesn't settle it either — both Jared Joneses are Pirates — the position
follows it, `Jared Jones (PIT SP)`. Both tabs take it from the same authority
row, so they agree, and the Sheet needs no formula that knows baseball has two
Max Muncys.

**Only the players about to be shown twice get one.** `visible` is every uid
that reaches a tab — ranked by a source, or on a roster, which together is
exactly the published board. There are three Jose Ramirezes in the pool and
only ever one on the board, so labelling the other two would be noise Kyle
cannot act on: it was 39 rows under the first version of this and is 12 under
this one. The test is the **displayed** name, not the match key, so
`Luis Garcia Jr.` and `Luis Garcia` are left alone — one key, two players, but
they already read differently.

**Across sports too**, because the Sheet compares across them: Kyle rosters
Spencer Jones the Nuggets forward and Blake has Spencer Jones the Yankees
outfielder, and each sport's own pool has exactly one of them. So each sport is
told what the other two are showing — `_names_elsewhere` reads it off their
published files. Jose Alvarado (NBA/MLB) and Ty Johnson (NFL/MLB) are the other
two live cases. The boards there are current, having just been rewritten by
rankings.py; the other sports' *roster* files are at worst one run old, which
only shows on the single run after a paste introduces a brand-new collision.

The cost, accepted knowingly and by Kyle: a name can acquire a label, or shed
one, because a ranking source picked its twin up overnight.

`prepare_authority` works out *what* each twin's label would be;
`visible_labels` decides *who* gets one, and **only rosters.py can call it**,
because only there is both the finished board and the resolved roster in hand.
`name` stays the real one throughout and `with_label` puts the label on at the
two points that write a file — the roster CSV, and the board rows rosters.py
is already rewriting to append to.

#### What the Overrides tab accepts

Which names carry a label changes with the rankings, so the label on any given
day is not something Kyle can be expected to track. Every form he might
reasonably type resolves, and all five are covered by the harness in
`apply_overrides`' own comment:

| Typed | Means | Handled by |
|---|---|---|
| `Max Muncy` | bare, while the label is on | the one-twin rule below |
| `Max Muncy (LAD)` | labelled, while it is off | `split_label` → team hint |
| `Max Muncy (ATH)` | the twin nobody owns | resolved, then *added* |
| `Mason Miller (ATH)` | a club that has since changed | team tokens split on `/` |
| `Jared Jones (PIT SP)` | club *and* position | hint split on the space |

A bare name resolves while the roster holds exactly one of the twins — without
that, 13 existing override rows would have quietly stopped finding their
player. **It only applies when the resolver came up empty**: if the resolver
named someone, that is the player, and `Max Muncy (ATH)` must not be rewritten
to whichever Max Muncy happens to be on a roster already.

With *two* owned twins and a bare name, the row is **skipped and reported**,
naming what to type. It used to add a third row called `Max Muncy` — the worst
of the three options, since the player is known and only which one isn't.

The tab is also filtered by its own `sport` column, so a name shared across
sports is never ambiguous there to begin with.

### aliases-`<sport>`.csv

Only needed when the **first initial differs** between the two sites, or the
first names do not begin alike (Jacob and Jake). For example:

```
carlton carrington,Bub Carrington     # NBA
marquise brown,Hollywood Brown        # NFL
jacob latz,Jake Latz                  # MLB
```

Check `output/unmatched_<sport>.csv` after each run. Rows labelled
`ranked, no name match` are actionable; `on authority, unranked` is expected
(the authority lists far more players than anyone ranks).

Or get everything at once:

```bash
python unresolved_report.py
```

It reads what the last runs wrote — rankings misses *and* roster misses, all
three sports — and shows each source's rank separately rather than a single
"best rank". That distinction matters: NBA blends a 400-deep dynasty list with
a 751-deep keeper one, so a keeper #170 is mid-table filler, not a near-miss
star. A blank in the dynasty column is the tell.

As of 2026-08-22 nothing meaningful is unresolved. The best-ranked miss in any
sport is NBA keeper #167 of 751, and only two of 159 NBA misses carry a dynasty
rank at all (best #357 of 400). Three rostered players aren't in their naming
authority — those can't be aliased, since the public leagues used for naming
carry narrower pools than Kyle's own leagues.

## History

Every run archives what it wrote:

```
output/history/boards/<sport>/YYYY-MM-DD.csv
output/history/rosters/<sport>/YYYY-MM-DD.csv
```

Movement — who's rising and falling, who got traded — is the one thing that
**cannot** be reconstructed after the fact, because every run overwrites the
live file. One file per day; re-running on the same day overwrites that day
rather than accumulating duplicates.

Costs about 160KB/day, so roughly 57MB/year. `output/` is gitignored, so this
doesn't touch the repo. To prune later:

```powershell
Get-ChildItem output\history -Recurse -File |
  Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-180) } | Remove-Item
```

## Automatic daily refresh

**Runs in GitHub Actions — no local machine involved.**
`.github/workflows/refresh.yml` refreshes the boards and rosters three times a day
and commits whatever changed back to this repo. Your Sheets read those files
from GitHub.

Twelve UTC cron slots and a gate that allows **one build per slot** (6am, 2pm
and 6pm Eastern), tracked in `output/_last_slot.txt`. GitHub cron has no
timezone, delivers this account's runs hours late, and queues rather than
guarantees -- so the gate
asks "has this slot been built", never "is it 7am". See **Two schedules
that must stay in order** for why that shape, and for the 6am floor.
`[skip ci]` on the commit stops the push retriggering the workflow forever.

`actions/cache` restores `.cache` between runs. Without it every run refetches
everything — Yahoo alone is 45 paginated requests for names that barely change.

To run it by hand: Actions -> Refresh boards and rosters -> Run workflow. A
manual run bypasses the time gate.

**History lives in git.** Each refresh is a dated commit, so to see an old
board:

```bash
git log --oneline -- output/combined_rankings_nba.csv
git show <sha>:output/combined_rankings_nba.csv
```

`output/history/` is still written when running locally but is gitignored — it
would only duplicate what the commits already hold.

### Running locally

Still works, for debugging or a change you want to see before pushing:

```bash
python rankings.py --sport all
python rosters.py --sport all
```

## Google Sheets

`sheets-import.gs` — Apps Script living in the sheet itself. It reads the
CSVs from this repo and depends on no local machine. With a read-only GitHub key
in the script property `GITHUB_KEY` it uses GitHub's API, which a private repo
needs; without one it uses `raw.githubusercontent.com`, which works only while
the repo is public. The league app reads the same files with its own copy of the
key. When the key expires both stop with 401 or 404: make a new one and replace it
in both.

**One sheet, all three sports.** It writes seven tabs and touches nothing else,
so the roster tabs you paste into are safe to keep alongside:

| Tab | From |
|---|---|
| `NBA Rankings` … `MLB Rankings` | `combined_rankings_<sport>.csv` |
| `NBA Rosters` … `MLB Rosters` | `rosters_<sport>.csv` |
| `Source Status` | `_source_status_<sport>.csv`, plus the **last refreshed** date |

A missing file is skipped with a log note rather than failing, so a sport with
no roster yet still imports its board.

**Setup / updating:** Extensions → Apps Script → paste the file → Save → run
`importAll` and approve the "unverified app" prompt → run `createDailyTrigger`.
That installs imports at about **6:30am, 2:30pm and 6:30pm** and deletes its own duplicates, so
re-running it is safe. `importRankings` survives as an alias so older triggers
keep working.

**The repo file does not sync to the sheet.** Any change here has to be pasted
in by hand, and `createDailyTrigger` re-run if the hours changed.

## The "current" rank switches with the season

FantasyPros publishes preseason/draft rankings out of season and
rest-of-season rankings during it, at different URLs, and the changeover month
differs per sport. `config/<sport>.json` lists the windows explicitly:

```json
"current": { "windows": [
  { "months": [5,6,7,8,9,10],  "url": "...overall-points-yahoo.php" },
  { "months": [11,12,1,2,3,4], "url": "...ros-overall-points-yahoo.php" }
]}
```

Explicit month lists rather than date arithmetic — the windows wrap the year
end, and a list is easy to eyeball. All 12 months must be covered; an
uncovered month warns and falls back to the first window.

| Sport | Preseason | In season |
|---|---|---|
| NBA | May–Oct `overall-points-yahoo` | Nov–Apr `ros-overall-points-yahoo` |
| NFL | Jan–Sep `half-point-ppr-superflex-cheatsheets` | Oct–Dec `ros-half-point-ppr-overall` |
| MLB | Nov–Apr `overall` | May–Oct `ros-overall` |

Expect a one-off "dropped sharply" warning at each changeover — rest-of-season
lists are shorter than preseason ones. It settles after the first run on the
new URL.

## Extra reference columns (`extra_ranks`)

A sport module may expose `extra_ranks()`, returning lists that become columns
but take **no part in the blended ordering**. MLB uses it for two weekly
PitcherList boards:

| Column | Source |
|---|---|
| `sp_rank` | "The List" — weekly top-100 starting pitchers |
| `rp_rank` | Closers/Holds/SOLDs — the **SOLDs** board |

They're pitcher-only, so blending them would treat every hitter as missing and
penalise the whole batting half of the board. They ride along like
`current_rank` instead.

Each entry declares the months it applies to (**May–Oct**). From November the
columns go null rather than carrying October's final post forward — a stale
ranking that still looks current is worse than a blank. Out-of-season runs skip
the fetch entirely.

**Finding the weekly post.** Each post lives at a brand-new URL, so rather than
guess the slug the code reads the category's WordPress RSS feed and takes item
one. Parse `<item>` blocks, not every `<link>` — the channel's own `<link>`
comes first and is the category page.

**Two traps in these posts:**

- The reliever post has **three tables with identical headers** — closers (50),
  holds (100), SOLDs (100). Matching on headers alone grabs the wrong list;
  always take the **last** match. The starter post's first table is an injury
  list, same hazard.
- Names carry welded-on tier markers: `Mason MillerT1`, `Dylan LeeT1`, on the
  first pitcher of each tier. Stripped with a trailing `T\d+` rule.

## Before you change common.py

```bash
python check_regression.py            # compare boards against tests/baseline_<sport>.csv
python check_regression.py --update   # re-bless after an intended change
```

One file feeds three sports, so a "harmless" tweak to the resolver can
reshuffle a board you weren't thinking about. The check re-runs the pipeline
with `--cache` (no network) and compares rank, player, position, team and
score. It deliberately ignores `current_rank` and the PitcherList columns,
which track live weekly sources and would otherwise cry wolf every few days.

It's been verified to catch a real break: disabling the first-initial pass
drops the NBA board from 584 to 574 rows.

**The baseline is a "before my change" snapshot, not permanent truth.** The
sources move most days — on 2026-08-24 the NBA board kept all 584 players but
reordered, while NFL gained 4 and lost 2 — so a baseline more than a day old
will differ for reasons that have nothing to do with your code.

The workflow that makes it meaningful:

```bash
python check_regression.py --update   # 1. bless current output
                                      # 2. make your change
python check_regression.py            # 3. any difference is YOURS
```

The check prints how old the baselines are, so a diff can be read correctly. A
few shifted values against a same-day baseline is the code; against a week-old
one it's the sites.

## Version control

`git init` was run on 2026-08-22 with everything committed except the cache
(~99MB, disposable), `output/`, and `run.log`.

One note: the repo lives inside a Drive-synced folder, which is fine for
single-machine use, but don't edit it from two machines at once — Drive can
sync `.git` mid-write.

Every source is public now, so nothing under version control is paid content.
If a future source needs manual exports under `imports/`, exclude them before
pushing anywhere.

## When a page changes

```bash
python rankings.py --sport nba --cache --inspect
```

Hard-won traps, each of which cost a real debugging pass:

- **Read raw HTML, never a browser's `innerText`.** CSS uppercases Hashtag's
  labels, so devtools shows `DYNASTY #1` while the HTML says `Dynasty#1`.
  Reading the rendered text produced a completely wrong diagnosis once already.
- **Hashtag cards are ragged.** Rookies render as `245 (NEW)` with no position,
  no stats and sometimes an empty `Keeper #`; Moussa Cisse (#290) has no age at
  all, just a bare `yo`. Only name, team, `yo` and `Dynasty #<n>` are required.
  Requiring more cost 58 players including Cameron Boozer at dynasty #10.
- **Yahoo cases team abbreviations differently per sport** — `SAS - C` for NBA,
  `Det - RB` for NFL. NFL parsed names fine while silently returning `None` for
  every position until this was fixed.
- **Yahoo's `count` is a row offset, not a page size.** It can't be widened.
- **FantasyPros:** read the `var ecrData` JSON, not the rendered table — the
  table abbreviates names (`J. Williams` is ambiguous). Same structure in all
  three sports.
- **Config files are read as `utf-8-sig`.** Notepad and PowerShell write a BOM
  that plain `json.loads` rejects.

## Known gaps

None of these is a fault; they are the shape of the sources.

- **`current_rank` covers only the top of each board** — roughly 280 of 600
  (NBA), 341 of 556 (NFL), 527 of 1,723 (MLB). FantasyPros ranks far fewer
  players than the dynasty sources, which go deep into prospects.
- **Names still needing aliases**: NBA ~150, MLB ~40, NFL ~10
  (`output/unmatched_<sport>.csv`, rows marked "add to aliases"). Mostly
  prospects the two sites spell differently. Worth a pass when convenient.
- **Hashtag's dynasty page serves its default 400 of ~750.** Going deeper needs
  an ASP.NET postback a plain GET cannot do.
- **NFL `current_rank` is one-QB from October.** No free FantasyPros
  rest-of-season superflex list exists — see the FantasyPros section.
