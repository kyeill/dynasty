"""
NFL sources: FantasyPros dynasty superflex + FantasyCalc, Yahoo names,
FantasyPros half-PPR ECR for the current-rank column.

Both dynasty sources are public, so there is nothing to export by hand. This
replaced the paywalled DLF CSV imports on 2026-08-22; the old reader is in git
history if it is ever wanted back.

The two disagree meaningfully, which is rather the point of blending them:
FantasyPros (expert consensus) puts Josh Allen at superflex #1, while
FantasyCalc (derived from real trades) has him 3rd behind Gibbs and
Smith-Njigba.

KeepTradeCut was the second source until 2026-11-23, when it moved its board
out of the HTML and behind a credentialed, version-stamped endpoint that
refuses an ordinary request. Its reader is kept here, and its config block
kept with `enabled: false`, so it can be switched back on in one line if that
ever reopens -- see `rank_sources`.
"""
from __future__ import annotations

import json
import re

from common import (Fetcher, fantasypros, pick_seasonal_window, to_num,
                    yahoo_player_list)
from roster_readers import absent_from_paste

# KTC ships the whole board inline as `playersArray`, carrying BOTH formats --
# superflexValues and oneQBValues -- so one fetch covers either. The rank we
# want is the scalar `rank` inside the format block, NOT the one nested in its
# tep/tepp/teppp tier-premium variants.
KTC_VALUE_KEY = "superflexValues"

# Anything that isn't one of these is a draft pick rather than a player. The
# Yahoo name list is offence-only, so kickers and defences are out of scope.
REAL_POSITIONS = {"QB", "RB", "WR", "TE"}


def _ktc_players(html: str):
    """The full board out of a KTC page, or None.

    Since 2026-09-08 the board lives in its own block --
    <script type="application/json" id="ktc-players"> -- and the inline code
    just reads it: `var playersArray = JSON.parse(document.getElementById(
    'ktc-players').textContent)`.

    The old reader found the text "playersArray" and decoded the next "[" after
    it. After the move, the next "[" belonged to `var oneQBPlayers = [...]`, a
    three-player start/sit widget, so KTC went from 464 players to 2 while the
    page itself was perfectly healthy. The floor caught it and the board ran on
    its last-good copy, but only a floor stood between that and a two-player
    KTC column. So: read the element by id, and require a real board's worth.

    An EMPTY list is not a board. From 2026-11-23 the page began shipping a
    literal `playersArray = []` and filling it from an endpoint, so the reader
    decoded [], called it a success, and said nothing -- 26 consecutive runs
    reported only "live pull had 0" while the real news was that the board had
    left the page. Falsy means not found.
    """
    m = re.search(r"""<script[^>]*id=["']ktc-players["'][^>]*>(.*?)</script>""",
                  html, re.S)
    if m:
        try:
            data = json.loads(m.group(1))
            if isinstance(data, list) and data:
                return data
        except ValueError:
            print("[warn] keeptradecut: ktc-players block did not parse")

    # The pre-2026-09 inline form, kept in case they move it back -- but only
    # when the "[" belongs to playersArray itself, never merely follows it.
    m = re.search(r"playersArray\s*=\s*\[", html)
    if m:
        try:
            data, _ = json.JSONDecoder().raw_decode(html, m.end() - 1)
            if isinstance(data, list) and data:
                return data
        except ValueError:
            pass
    return None


def _keeptradecut(cfg: dict, fetch: Fetcher) -> list[dict]:
    html = fetch(cfg["url"], max_age_hours=float(cfg.get("cache_hours", 0)))
    players = _ktc_players(html)
    if players is None:
        print("[warn] keeptradecut: no player board found in the page "
              "(neither #ktc-players nor a non-empty inline playersArray). "
              "Since 2026-11-23 the board is fetched client-side from "
              "/dynasty-rankings/player-pool, which an ordinary request "
              "cannot read -- this source may simply no longer be scrapable.")
        return []

    key = cfg.get("value_key", KTC_VALUE_KEY)
    rows = []
    for p in players:
        if p.get("position") not in REAL_POSITIONS:
            continue
        rank = to_num((p.get(key) or {}).get("rank"))
        if rank is None:
            continue
        rows.append({"name": (p.get("playerName") or "").strip(),
                     "team": p.get("team"),
                     "pos": p.get("position"),
                     "rank": int(rank)})
    return rows


def _fantasycalc(cfg: dict, fetch: Fetcher) -> list[dict]:
    """FantasyCalc's public values API -- JSON, no key, no session.

    Replaced KTC on 2026-12-08. The page at /dynasty-rankings renders
    client-side and holds nothing, so this reads the API the page itself calls.

    `numQbs` is the parameter that matters and the one worth distrusting, since
    a quietly-1QB board is the same silent-wrong-answer trap the FantasyPros
    `expect` guard exists for. So it is verified rather than assumed: in a
    superflex board quarterbacks crowd the top, and in a 1QB board they do not.
    numTeams and ppr were measured and change nothing -- no player moves more
    than 7 places across 10/12/14 teams or standard/half/full PPR -- so they
    are sent for completeness, not because the values turn on them.

    Draft picks arrive as position "PICK" and fall out through REAL_POSITIONS
    along with the kickers and defences, which is why there is no pick handling
    here.
    """
    raw = fetch(cfg["url"], slug="fantasycalc-dynasty",
                max_age_hours=float(cfg.get("cache_hours", 0)))
    try:
        data = json.loads(raw)
    except ValueError:
        print("[warn] fantasycalc: response was not JSON")
        return []
    if not isinstance(data, list):
        print(f"[warn] fantasycalc: expected a list, got {type(data).__name__}")
        return []

    rows = []
    for p in data:
        player = p.get("player") or {}
        pos = player.get("position")
        if pos not in REAL_POSITIONS:
            continue
        rank = to_num(p.get("overallRank"))
        if rank is None:
            continue
        rows.append({"name": (player.get("name") or "").strip(),
                     "team": player.get("maybeTeam"),
                     "pos": pos,
                     "rank": int(rank)})

    _check_superflex(rows, cfg)
    return rows


def _check_superflex(rows: list[dict], cfg: dict) -> None:
    """Refuse to believe the format parameter; measure it.

    A 1QB board served under numQbs=2 would read as a perfectly healthy source
    -- right row count, right names, plausible order -- while quietly demoting
    every quarterback Kyle's superflex league values most. The signal is sharp
    enough to test: with QBs worth two starting slots, several sit inside the
    top 15. In a 1QB board the best of them is around #15 and the rest far
    below.
    """
    want = cfg.get("expect_qbs_in_top_15")
    if not want:
        return
    qbs = sum(1 for r in rows[:15] if r["pos"] == "QB")
    if qbs < int(want):
        print(f"[warn] fantasycalc: only {qbs} QB(s) in the top 15, expected "
              f"at least {want}. This looks like a 1QB board, not superflex -- "
              f"check the numQbs parameter before trusting it.")
    else:
        print(f"[check] fantasycalc: {qbs} QBs in the top 15 -- superflex "
              f"confirmed")


def _fantasypros_dynasty(cfg: dict, fetch: Fetcher) -> list[dict]:
    """Same embedded ecrData as the current-rank pages, just a different URL.

    Which means the same trap: the slug lies, so the configured `expect` is
    checked against the page's own metadata. Without it a silent swap to a 1QB
    or a redraft list would sail straight through -- the current-rank pages
    have been guarded since 2026-10-09 and this one had not.
    """
    return [{"name": r["name"], "team": r.get("team"), "rank": r["current_rank"]}
            for r in fantasypros(cfg["url"], fetch, cfg.get("expect"),
                                 name="fp_dynasty")]


# ------------------------------------------------------------ interface ----


#: Every reader this module knows how to drive. A source is fetched when it
#: appears BOTH here and in the config without `enabled: false`, which is how
#: KTC can sit dormant -- reader intact, nothing fetched, no status row, no
#: health check -- until the day its board is readable again. Reviving it is
#: one word in config/nfl.json; so is standing this one down if it is ever
#: FantasyCalc that goes dark.
READERS = {
    "fp_dynasty": _fantasypros_dynasty,
    "fantasycalc": _fantasycalc,
    "ktc": _keeptradecut,
}


def enabled_sources(cfg: dict) -> dict:
    """The configured sources that are switched on, in config order."""
    return {name: c for name, c in cfg["sources"].items()
            if c.get("enabled", True) and name in READERS}


def rank_sources(cfg: dict, fetch: Fetcher) -> dict:
    live = enabled_sources(cfg)
    dormant = [n for n in cfg["sources"] if n not in live]
    if dormant:
        print(f"[sources] standing down: {', '.join(dormant)} "
              f"(enabled: false in config)")
    return {name: READERS[name](c, fetch) for name, c in live.items()}


def _one_position(pos) -> str:
    """Yahoo lists dual eligibility as "RB,TE". Keep the last -- Kyle's call.

    Deliberately NFL-only, and it must stay that way. One player out of 501 is
    dual-eligible here, so a single position costs nothing. MLB (352 multi-
    position rows) and NBA (193) are the opposite case: that eligibility is the
    useful part, and collapsing "UT,SP" would strip Ohtani of the hitter half.
    """
    parts = [p.strip() for p in str(pos or "").split(",") if p.strip()]
    return parts[-1] if parts else ""


def name_authority(cfg: dict, fetch: Fetcher) -> list[dict]:
    rows = yahoo_player_list(cfg["name_authority"], fetch)
    for r in rows:
        r["pos"] = _one_position(r.get("pos"))
    rows += absent_from_paste(rows, cfg, fetch, "nfl", _one_position)

    # The column is supposed to be QB/RB/WR/TE and nothing else -- the list is
    # offence-only. Anything else here means a parse has gone wrong somewhere
    # upstream, which is exactly how the "PUP-P" injury badge got as far as the
    # published board. Report it rather than letting it ride a second time.
    odd = sorted({r["pos"] for r in rows if r["pos"] and r["pos"] not in REAL_POSITIONS})
    if odd:
        print(f"[warn] yahoo: position(s) outside {sorted(REAL_POSITIONS)}: {odd}")
    return rows


def current_rank(cfg: dict, fetch: Fetcher) -> list[dict]:
    window = pick_seasonal_window(cfg["current"])
    return fantasypros(window.get("url", ""), fetch, window.get("expect"),
                       name="current")


def inspect(cfg: dict, fetch: Fetcher) -> None:
    for key, scfg in enabled_sources(cfg).items():
        rows = READERS[key](scfg, fetch)
        print(f"{key}: {len(rows)} players")
        for r in rows[:5]:
            print("   ", r)
        print()
    print(f"yahoo: {len(yahoo_player_list(cfg['name_authority'], fetch))} players")
