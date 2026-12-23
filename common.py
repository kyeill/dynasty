"""
Shared machinery for every sport.

Nothing here knows about basketball, football or baseball. The sport-specific
parsers live in sources_<sport>.py and call into this.

NO PANDAS, NO NUMPY. Windows Smart App Control blocks numpy's ARM64 binaries
on this machine -- they are unsigned and too rarely downloaded to have built up
a reputation -- which took the whole project down on 2026-08-22. Everything
here runs on the standard library plus requests, lxml and openpyxl, none of
which SAC objects to. Do not reintroduce pandas.

Tables are plain `list[dict]`. Indexed tables are `dict[key, row]`.

Laid out in labelled sections, in dependency order:

    tiny table          CSV in and out, number coercion
    fetch               HTTP with a per-source cache, HTML to tables
    name keys           the hard part -- normalising, resolving and indexing
                        player names across sites that disagree about them
    blend               weighted rank blending
    value               the 100-at-#1 value curve
    shared sources      Yahoo, FantasyPros and Google Sheets readers
    guards and history  last-good fallback, staleness, daily snapshots

It stays one file on purpose. Every function here is sport-agnostic machinery,
several of the sections lean on each other, and a change to any of them can
reshuffle all three boards -- which is what check_regression.py is for. Run it
after touching anything in here.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import sys
import time
import unicodedata
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

# Every script here prints player names, and Windows hands a piped stdout
# cp1252, which raises on the first Jokic -- so `python rankings.py > log` or
# any run captured by another script died partway through the top-10 table
# while the pipeline itself was perfectly healthy. Done on import because
# every entry point imports this module and none of them should have to
# remember. Actions runs UTF-8 already and is unaffected.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError, ValueError):
        pass

HERE = Path(__file__).resolve().parent
CACHE_DIR = HERE / ".cache"
OUTPUT_DIR = HERE / "output"
HISTORY_DIR = OUTPUT_DIR / "history"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


# ------------------------------------------------------------- tiny table ----


def to_num(value):
    """Text or number -> float, or None. The stand-in for pd.to_numeric."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return None if value != value else float(value)   # NaN check
    s = str(value).strip().replace(",", "")
    if not s or s.lower() in ("nan", "none", "-", "--"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def fmt_num(value):
    """Blank for None, otherwise the value's own repr.

    Deliberately does NOT strip ".0" from floats. Ranks are stored as int and
    scores as float, and collapsing 1.0 to 1 would erase that distinction --
    a score column would start looking like a rank column.
    """
    return "" if value is None else str(value)


def read_csv(path, comment: str | None = None) -> list[dict]:
    """CSV -> list of dicts. utf-8-sig so a BOM never becomes part of a header."""
    path = Path(path)
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as fh:
        lines = fh.readlines()
    if comment:
        lines = [ln for ln in lines if not ln.lstrip().startswith(comment)]
    return list(csv.DictReader(lines))


def write_csv(path, rows: list[dict], fieldnames: list[str] | None = None) -> None:
    """list of dicts -> CSV, UTF-8 with BOM so Excel keeps its accents."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if fieldnames is None:
        fieldnames = list(rows[0].keys()) if rows else []
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: fmt_num(r.get(k)) if isinstance(r.get(k), float)
                        else ("" if r.get(k) is None else r.get(k))
                        for k in fieldnames})


# ----------------------------------------------------------------- fetch ----


class Fetcher:
    """HTTP with a cache that can be given a per-source lifetime.

    `max_age_hours` matters for player-list pages: they cost many paginated
    requests but only yield names and positions, which barely change. Refresh
    those weekly and the ranking pages every run.
    """

    def __init__(self, use_cache: bool = False, delay: float = 2):
        self.use_cache = use_cache
        self.delay = delay
        CACHE_DIR.mkdir(exist_ok=True)

    def _fresh(self, cached: Path, max_age_hours: float) -> bool:
        if not cached.exists():
            return False
        if self.use_cache:
            return True
        return (max_age_hours > 0
                and (time.time() - cached.stat().st_mtime) / 3600 < max_age_hours)

    def __call__(self, url: str, slug: str | None = None,
                 max_age_hours: float = 0) -> str:
        if slug is None:
            slug = re.sub(r"[^a-z0-9]+", "-", url.lower().split("://", 1)[-1]).strip("-")
        cached = CACHE_DIR / f"{slug[:120]}.html"
        if self._fresh(cached, max_age_hours):
            return cached.read_text(encoding="utf-8", errors="replace")

        print(f"[fetch] GET {url[:110]}")
        resp = requests.get(url, headers={"User-Agent": UA}, timeout=45)
        resp.raise_for_status()
        cached.write_text(resp.text, encoding="utf-8")
        time.sleep(self.delay)  # be a polite guest on someone else's server
        return resp.text

    def post_json(self, url: str, payload: dict, slug: str,
                  max_age_hours: float = 0) -> dict:
        """Same caching, for sources that only answer a JSON POST (Fantrax)."""
        cached = CACHE_DIR / f"{slug}.json"
        if self._fresh(cached, max_age_hours):
            return json.loads(cached.read_text(encoding="utf-8"))

        print(f"[fetch] POST {url[:110]}")
        resp = requests.post(url, json=payload, timeout=45,
                             headers={"User-Agent": UA,
                                      "Content-Type": "application/json"})
        resp.raise_for_status()
        cached.write_text(resp.text, encoding="utf-8")
        time.sleep(self.delay)
        return resp.json()


def page_text(html: str) -> str:
    """Visible text of a page, tags collapsed to single spaces.

    Always work from this or the raw HTML -- never a browser's innerText, which
    reflects CSS text-transform and will lie to you about capitalisation.
    """
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style"]):
        tag.decompose()
    return re.sub(r"[ \t\xa0]+", " ", soup.get_text(" "))


def html_tables(html: str) -> list[list[list[str]]]:
    """Every <table> as a grid of cell text. The stand-in for pd.read_html."""
    from lxml import html as lhtml
    try:
        doc = lhtml.fromstring(html)
    except Exception:  # noqa: BLE001 - malformed markup is not our problem
        return []
    grids = []
    for table in doc.xpath("//table"):
        grid = []
        for tr in table.xpath(".//tr"):
            cells = tr.xpath("./td | ./th")
            if cells:
                grid.append([c.text_content().strip() for c in cells])
        if grid:
            grids.append(grid)
    return grids


def grid_to_rows(grid: list[list[str]]) -> list[dict]:
    """First row is the header. Blank/duplicate headers get positional names."""
    if not grid:
        return []
    header, seen = [], {}
    for i, h in enumerate(grid[0]):
        h = h.strip() or f"col{i}"
        if h in seen:
            seen[h] += 1
            h = f"{h}.{seen[h]}"
        else:
            seen[h] = 0
        header.append(h)
    return [dict(zip(header, r + [""] * (len(header) - len(r))))
            for r in grid[1:]]


# ------------------------------------------------------------ name keys ----

SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}


def normalize_name(raw) -> str:
    """Fold a display name to a stable join key.

    Only ever used for matching -- never for output. Display names come from
    the naming authority verbatim, diacritics and all.
    """
    s = unicodedata.normalize("NFKD", str(raw))
    s = "".join(c for c in s if not unicodedata.combining(c))  # Jokić -> Jokic
    s = s.lower().replace("\xa0", " ")
    s = re.sub(r"[.'’`]", "", s)            # P.J. -> pj, O'Neale -> oneale
    s = re.sub(r"[^a-z0-9]+", " ", s)            # hyphens -> space
    parts = [p for p in s.split() if p]
    while len(parts) > 2 and parts[-1] in SUFFIXES:
        parts.pop()
    return " ".join(parts)


_DISPLAY_LABEL = re.compile(r"\s*\(([^)]*)\)\s*$")


def split_label(name) -> tuple:
    """'Max Muncy (LAD)' -> ('Max Muncy', 'LAD'); anything else -> (name, None).

    prepare_authority appends the team to a display name two players share, so
    the name Kyle reads on the board is also the name he can type on the
    Overrides tab. This takes it back off and hands it over as a team hint,
    which is exactly what the resolver needs to tell the two apart.
    """
    s = str(name or "")
    m = _DISPLAY_LABEL.search(s)
    return (s[:m.start()], m.group(1)) if m else (s, None)


def initial_key(key: str) -> str | None:
    """'giannis antetokounmpo' -> 'g antetokounmpo'."""
    parts = key.split()
    if len(parts) < 2:
        return None
    return parts[0][0] + " " + " ".join(parts[1:])


# Dynasty lists rank tradeable draft picks alongside people. They will never
# be on a roster, so they must not be treated as unmatched players.
#   Hashtag keeper : "2026 Draft Pick 1", "2026 Draft Picks 3-4"
#   HarryKnowsBall : "2027 early 1st", "2028 mid 1st"
_NOT_A_PLAYER = re.compile(
    r"\bdraft\s+picks?\b"
    r"|\bpick\s+\d"
    r"|^\s*(?:19|20)\d{2}\s+(?:early|mid|late|comp)?\s*\d*(?:st|nd|rd|th)\b",
    re.I,
)


def is_player(name) -> bool:
    return not _NOT_A_PLAYER.search(str(name))


# Yahoo shortens the first name when the full one is too long for its column:
# "G. Antetokounmpo", "M. Valdes-Scantling". One initial, a dot, then a space.
# Real names survive: "P.J. Washington" has a second initial where the space
# would be, so it does not match.
ABBREVIATED = re.compile(r"^[A-Z]\.\s")


def expand_abbreviated(name, uid, sources) -> str:
    """Recover a full first name from a ranking source, which never abbreviates.

    Data-driven rather than rule-based: ask the other sources what they call
    this player instead of guessing which initials are shorthand.
    "J. Michael Gyllenborg" becomes "John Michael Gyllenborg" because
    FantasyPros has the long form, while "J. Michael Sturdivant" stays put
    because every source agrees that IS his name.
    """
    if not isinstance(name, str) or not ABBREVIATED.match(name):
        return name
    best = name
    for table in sources:
        row = (table or {}).get(uid)
        if not row:
            continue
        cand = row.get("name")
        if (isinstance(cand, str) and not ABBREVIATED.match(cand)
                and len(cand) > len(best)):
            best = cand
    return best


def save_fullnames(mapping: dict, sport: str) -> None:
    """Share expansions with rosters.py, which has no ranking sources of its own."""
    if not mapping:
        return
    CACHE_DIR.mkdir(exist_ok=True)
    (CACHE_DIR / f"fullnames-{sport}.json").write_text(
        json.dumps(mapping, indent=1, ensure_ascii=False), encoding="utf-8")


def load_fullnames(sport: str) -> dict:
    path = CACHE_DIR / f"fullnames-{sport}.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {}


def load_aliases(path: Path) -> dict:
    """aliases-<sport>.csv: any_spelling,authority_spelling (both normalized)."""
    path = Path(path)
    if not path.exists():
        path.write_text(
            "# Manual overrides for names that do not match automatically.\n"
            "# Only needed when the FIRST INITIAL differs between two sites --\n"
            "# accents, suffixes, punctuation, abbreviated first names and\n"
            "# space-less names are all handled automatically.\n"
            "# Format: source_spelling,authority_spelling\n",
            encoding="utf-8")
        return {}
    mapping = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "," not in line:
            continue
        alias, canonical = line.split(",", 1)
        mapping[normalize_name(alias)] = normalize_name(canonical)
    return mapping


def _tokens(val) -> set:
    return {p.strip().upper() for p in re.split(r"[/,]", str(val or "")) if p.strip()}


def prepare_authority(rows: list[dict], aliases: dict) -> dict:
    """Index the naming authority, giving genuinely distinct players distinct ids.

    Baseball breaks the assumption that a name identifies a player. Fantrax's
    MLB pool has 152 duplicated names in 9,926 -- three Jose Ramirezes (CLE 3B,
    DET OF, DET RP). Collapsing those would quietly bind a star's ranking to a
    middle reliever.

    So the index is a uid: the plain name key when unique, else name|team, else
    name|team|pos. Two players still identical after that are genuinely
    indistinguishable from the data we have.
    """
    keyed = []
    counts = {}
    for r in rows:
        k = normalize_name(r.get("name"))
        k = aliases.get(k, k)
        keyed.append((k, r))
        counts[k] = counts.get(k, 0) + 1

    out, dup_uid = {}, {}
    for k, r in keyed:
        uid = k if counts[k] == 1 else f"{k}|{str(r.get('team') or '?').lower()}"
        dup_uid[uid] = dup_uid.get(uid, 0) + 1
    for k, r in keyed:
        uid = k if counts[k] == 1 else f"{k}|{str(r.get('team') or '?').lower()}"
        if dup_uid[uid] > 1:
            uid = f"{uid}|{str(r.get('pos') or '?').lower()}"
        if uid in out:
            continue                      # first wins, as before
        row = dict(r)
        row["key"] = k
        out[uid] = row
    _prepare_labels(out)
    return out


# ---- two players, one name -------------------------------------------------
#
# Distinct uids were never enough, because the Sheet joins the Rankings and
# Rosters tabs BY NAME. A lookup for "Max Muncy" found whichever of the two
# came first, so the Dodgers third baseman somebody actually rosters was
# showing the Athletics infielder's rank, position and value.
#
# The answer is to append the club to the name itself -- "Max Muncy (LAD)" --
# so the join has something unique to land on and the Sheet needs no formula
# that knows baseball contains two Max Muncys. prepare_authority works out
# WHAT the label would be; visible_labels decides WHO gets one, and only
# rosters.py can call it, because only there is it known which players end up
# on a tab at all.


def _prepare_labels(auth: dict) -> None:
    """Work out the label each player would carry if he ever needed one.

    Every row gets one, not just this sport's twins -- a name can also collide
    with a player in another sport, where this authority cannot see him. Kyle
    rosters one Spencer Jones in the NBA and Blake another in MLB.

    Applied to nobody here. `name` stays the real one throughout, and the label
    is put on at the two points that write a file.
    """
    for row in auth.values():
        # Fantrax slash-joins a traded player's clubs -- "ATH/SD" for Mason
        # Miller -- and the one he plays for now is the last.
        row["label"] = str(row.get("team") or "?").split("/")[-1].strip().upper() or "?"

    # Two of a name on one club, told apart only by position: both Jared
    # Joneses are Pirates. Rare, so the position is paid for only where the
    # club alone has not settled it.
    seen = Counter(row["key"] for row in auth.values())
    tied = [row for row in auth.values() if seen[row["key"]] > 1]
    for row in tied:
        if sum(1 for r in tied
               if r["key"] == row["key"] and r["label"] == row["label"]) > 1:
            row["label"] += " " + str(row.get("pos") or "?").split(",")[0].upper()


def visible_labels(auth: dict, visible: set, elsewhere=()) -> dict:
    """{uid: label} for the players whose name is about to be shown twice.

    `visible` is every uid of this sport that reaches one of Kyle's tabs:
    ranked by a source, or on a roster, which together is exactly the published
    board. `elsewhere` is the names the OTHER sports are showing, because his
    Sheet compares across them -- he rosters one Spencer Jones in the NBA and
    Blake another in MLB.

    Two players sharing a name is harmless until both are in front of him.
    There are three Jose Ramirezes in the pool and only ever one on the board;
    labelling the other two would be noise he cannot act on.

    So the test is the DISPLAYED name, not the match key. "Luis Garcia Jr."
    and "Luis Garcia" fold to one key and are two different players, but they
    already read differently on a tab and need no help.

    The cost of deciding it this way, accepted knowingly and by Kyle: a name
    can acquire a label -- or shed one -- because a ranking source picked the
    twin up overnight. In exchange, a handful of rows carry one instead of
    every player who happens to have a namesake in a 9,900-player pool.
    """
    shown = Counter(auth[uid]["name"] for uid in visible if uid in auth)
    shown.update(elsewhere)
    return {uid: auth[uid]["label"] for uid in visible
            if uid in auth and auth[uid].get("label")
            and shown[auth[uid]["name"]] > 1}


def with_label(name, label) -> str:
    """'Max Muncy' + 'LAD' -> 'Max Muncy (LAD)'. Idempotent, and None-safe."""
    plain, _ = split_label(name)
    return f"{plain} ({label})" if label else plain


def same_first_name(a: str, b: str) -> bool:
    """Could two keys with one surname and one initial be the same man?

    'g'/'giannis' (shortened) and 'nic'/'nicolas' (nickname) could. 'braelon'
    and 'brandon' are two people, whatever their initials say.
    """
    x, y = a.split()[0], b.split()[0]
    return x.startswith(y) or y.startswith(x)


def build_resolver(auth: dict):
    """Map a source's (key, team, pos) onto the authority's uid for that player.

    Passes, each firing only when the one before missed:

      1. exact key
      2. exact key + team   -- only when the name alone is ambiguous
      3. exact key + pos    -- when team cannot settle it either
      4. first-initial      -- Yahoo shortens the first name when two players
                               share a surname ('G. Antetokounmpo') and uses
                               nicknames ('Alex Sarr', 'Nic Claxton'). The
                               first names must also fit each other: on
                               2026-12-21 Yahoo's list came back without
                               Braelon Allen, and Brandon Allen was given his
                               rankings. A nickname that does not fit (Jake
                               for Jacob) goes in aliases-<sport>.csv; a
                               shared team proves nothing (Kendall and Kobe
                               Brown)
      5. space-less         -- exported CSVs lose the space ('JoshAllen')

    A pass only counts when it lands on exactly one player. OKC rosters both
    Jalen and Jaylin Williams; guessing between them is worse than reporting
    the miss, and the same goes for the Jose Ramirezes.
    """
    by_key: dict[str, list[str]] = {}
    for uid, row in auth.items():
        by_key.setdefault(row["key"], []).append(uid)

    unique = {k: v[0] for k, v in by_key.items() if len(v) == 1}
    by_initial: dict[str, list[str]] = {}
    by_squashed: dict[str, list[str]] = {}
    for k, uid in unique.items():
        ik = initial_key(k)
        if ik:
            by_initial.setdefault(ik, []).append(uid)
        by_squashed.setdefault(k.replace(" ", ""), []).append(uid)

    def resolve(key: str, team=None, pos=None) -> str | None:
        cands = by_key.get(key)
        if cands:
            if len(cands) == 1:
                return cands[0]
            # Team first. A traded player's team can be slash-joined on the
            # authority side -- Fantrax writes "ATH/SD" for Mason Miller while
            # every other source says "SD" -- so compare token sets.
            if team:
                want = _tokens(team)
                hit = [u for u in cands if want & _tokens(auth[u].get("team"))]
                if len(hit) == 1:
                    return hit[0]
                if len(hit) > 1:
                    cands = hit
            # Position, when team cannot settle it. Both Jared Joneses are on
            # PIT (SP vs 1B), and Edwin Diaz was traded to LAD while the
            # authority still has him on NYM, so his team matches neither.
            if pos:
                want = _tokens(pos)
                hit = [u for u in cands if want & _tokens(auth[u].get("pos"))]
                if len(hit) == 1:
                    return hit[0]
            return None  # ambiguous -- report it rather than guess
        ik = initial_key(key)
        if ik and len(by_initial.get(ik, [])) == 1:
            uid = by_initial[ik][0]
            if same_first_name(key, auth[uid]["key"]):
                return uid
        if " " not in key and len(by_squashed.get(key, [])) == 1:
            return by_squashed[key][0]
        return None

    return resolve


def index_by_key(rows: list[dict], aliases: dict, resolve=None) -> dict:
    """Index a source table by the authority's uid.

    Passes the source's own team and position through when it has them, so an
    ambiguous name can still be resolved -- that is what saves the three Jose
    Ramirezes.
    """
    out = {}
    for r in rows:
        k = normalize_name(r.get("name"))
        k = aliases.get(k, k)
        uid = k
        on_auth = True
        if resolve is not None:
            hit = resolve(k, r.get("team"), r.get("pos"))
            on_auth = hit is not None
            uid = hit if hit is not None else k
        if uid in out:
            continue                      # first wins
        row = dict(r)
        row["key"] = k
        row["on_authority"] = on_auth
        out[uid] = row
    return out


# ----------------------------------------------------------------- blend ----


def blend(frames: dict, weights: dict, policy: str) -> list[dict]:
    """Weighted blend of ranking sources. Lower is better.

    blended_score = sum(weight * rank) / sum(weight), sorted ascending.
    """
    all_keys = set()
    for f in frames.values():
        all_keys |= set(f)
    lasts = {n: max((to_num(r.get("rank")) or 0) for r in f.values()) if f else 0
             for n, f in frames.items()}

    rows = []
    for key in sorted(all_keys):
        ranks, used, matched = {}, {}, []
        for name, frame in frames.items():
            if key in frame:
                ranks[name] = to_num(frame[key].get("rank"))
                used[name] = weights[name]
                matched.append(name)
            elif policy == "penalty":
                ranks[name] = float(lasts[name]) + 1
                used[name] = weights[name]

        if policy == "drop" and len(matched) < len(frames):
            continue
        if not matched:
            continue

        total_w = sum(used.values()) or 1.0
        row = {
            "key": key,
            "blended_score": round(
                sum(used[n] * ranks[n] for n in used) / total_w, 3),
            # Counts sources that actually LISTED the player. Under "penalty"
            # every source contributes a number, so this must not be derived
            # from the scoring inputs or it would be constant.
            "sources_matched": len(matched),
        }
        for name in frames:
            row[f"{name}_rank"] = int(ranks[name]) if name in matched else None
        rows.append(row)

    # Ties break toward the player confirmed by more sources.
    rows.sort(key=lambda r: (r["blended_score"], -r["sources_matched"]))
    return rows


# ----------------------------------------------------------------- value ----


def value_scale(replacement: int, top20_ratio: float = 2.1, anchor: int = 20):
    """Build a rank -> value function. #1 is 100, replacement level is 0.

        value(r) = 100 * (r^-a - R^-a) / (1 - R^-a)

    `R` is the replacement rank -- the last rostered player in the league, so
    beyond it a player is freely available and worth nothing. That zero point
    is what makes the numbers additive in any meaningful sense: two players
    worth 20 really do represent 40 of surplus over what you could have for
    free. Without it, stacking enough bench players would "equal" a star.

    `a` controls top-heaviness and is solved from `top20_ratio` -- how many
    top-20 players the #1 player is worth -- rather than being set directly,
    so the shape stays honest if roster sizes change. Solving per sport also
    makes the sports agree at the anchor despite very different depths.
    """
    R = int(replacement)

    def curve(r, a):
        r = to_num(r)
        if r is None or r >= R:
            return 0.0
        r = max(r, 1.0)
        # Below this, R**-a rounds to exactly 1.0 and the term collapses to
        # 0/0. The a->0 limit is the logarithmic curve, so use it directly.
        if a < 1e-6:
            return 100.0 * math.log(R / r) / math.log(R)
        w = R ** -a
        return 100.0 * (r ** -a - w) / (1 - w)

    flattest = curve(1, 0.0) / curve(anchor, 0.0)
    # Tolerance, because NFL's flattest is 2.0999... against a 2.1 target and
    # warning about that every run is noise, not information.
    if top20_ratio < flattest - 0.01:
        print(f"[warn] value: #1 = {top20_ratio}x #{anchor} is flatter than "
              f"this curve allows (min {flattest:.2f}x) -- using the flattest")
        a = 0.0
    else:
        lo, hi = 0.0, 2.0
        for _ in range(200):
            mid = (lo + hi) / 2
            if curve(1, mid) / curve(anchor, mid) < top20_ratio:
                lo = mid
            else:
                hi = mid
        a = (lo + hi) / 2

    return lambda r: round(curve(r, a), 1)


# ------------------------------------------------------- shared sources ----


# "SAS - C", "Det - RB". The spaces around the hyphen are load-bearing: Yahoo
# puts an injury badge in an EARLIER span -- "PUP-P" for the physically-unable-
# to-perform list -- which without them parses as team "PUP", position "P" and
# beat the real "Ind - WR" to it. Six NFL players were mis-positioned that way.
_YAHOO_POS_RE = re.compile(r"^([A-Za-z]{2,3})\s+-\s+(.+)$")


def yahoo_rows(html: str) -> list[dict]:
    """(name, team, position) from one Yahoo fantasy player-list page.

    Yahoo renders the name in <a class="name"> and "TEAM - POS" in a small
    sibling span, both inside the same <td>. The team abbreviation is
    upper-case on the NBA site ("SAS - C") but title-case on the NFL one
    ("Det - RB"), so match either and normalize up.
    """
    soup = BeautifulSoup(html, "lxml")
    rows = []
    for a in soup.select("a.name"):
        name = a.get_text(strip=True)
        if not name:
            continue
        cell = a.find_parent("td") or a.parent
        team = pos = None
        for span in cell.find_all("span"):
            m = _YAHOO_POS_RE.match(span.get_text(" ", strip=True))
            if m:
                team, pos = m.group(1).upper(), re.sub(r"\s+", "", m.group(2))
                break
        rows.append({"name": name, "team": team, "pos": pos})
    return rows


def yahoo_player_list(cfg: dict, fetch: Fetcher) -> list[dict]:
    """Walk a Yahoo player list until a page comes back empty.

    `count` is a row OFFSET, not a page size -- it cannot be widened, so a full
    list costs one request per 25 players. Hence the long cache lifetime.
    """
    tmpl = cfg["url_template"]
    ttl = float(cfg.get("cache_hours", 168))
    step = int(cfg.get("page_size", 25))
    rows, seen, offset, pages = [], set(), 0, 0
    for _ in range(int(cfg.get("max_pages", 40))):
        html = fetch(tmpl.format(offset=offset),
                     slug=f"{cfg['slug']}-{offset:04d}", max_age_hours=ttl)
        page = yahoo_rows(html)
        if not page:
            break
        for r in page:
            if r["name"] not in seen:
                seen.add(r["name"])
                rows.append(r)
        offset += step
        pages += 1
    print(f"[fetch] {cfg['slug']}: {pages} pages")
    return rows


def pick_seasonal_url(cfg: dict, today=None) -> str:
    """Choose a URL based on the month.

    Every sport wants preseason rankings out of season and rest-of-season
    rankings during it, and the changeover month differs per sport. Windows are
    listed explicitly rather than computed, because they wrap the year end
    (Nov-Apr) and explicit month lists are easier to check than date
    arithmetic.
    """
    return pick_seasonal_window(cfg, today).get("url", "")


def pick_seasonal_window(cfg: dict, today=None) -> dict:
    """The whole window, not just its URL, so callers can read its `expect`."""
    if "url" in cfg and "windows" not in cfg:
        return cfg
    month = (today or date.today()).month
    for window in cfg.get("windows", []):
        if month in window.get("months", []):
            return window
    fallback = (cfg.get("windows") or [{}])[0]
    print(f"[warn] no seasonal window covers month {month} -- using "
          f"{fallback.get('url', cfg.get('url', ''))}")
    return fallback


# When a FantasyPros page says it last updated, keyed by the name rankings.py
# knows the source as. Filled as a side effect of reading the page, because the
# date has to travel from a sources_<sport>.py reader to the status rows that
# rankings.py builds, and threading it through every reader signature to carry
# one string would cost more than it saves.
PUBLISHED: dict = {}


def _published_date(obj: dict) -> str | None:
    """When a FantasyPros page last republished, as an ISO date.

    `last_updated_ts` is a unix timestamp, so it is unambiguous. `last_updated`
    is "10/08" with no year and needs the year guessed -- take the current one
    and step back if that lands in the future, which is what a December date
    read in January looks like. ecrData's own `year` is no help: it is the
    SEASON's year and says the wrong thing across the turn of one.
    """
    ts = obj.get("last_updated_ts")
    if ts:
        try:
            return date.fromtimestamp(int(ts)).isoformat()
        except (TypeError, ValueError, OSError, OverflowError):
            pass
    m = re.match(r"\s*(\d{1,2})/(\d{1,2})\s*$", str(obj.get("last_updated") or ""))
    if not m:
        return None
    today = date.today()
    try:
        when = date(today.year, int(m.group(1)), int(m.group(2)))
    except ValueError:
        return None
    if when > today:
        when = when.replace(year=today.year - 1)
    return when.isoformat()


def fantasypros(url: str, fetch: Fetcher, expect: dict | None = None,
                name: str | None = None) -> list[dict]:
    """FantasyPros ships the full ranking inline as `var ecrData = {...}`.

    Go after the JSON, not the rendered table: the table abbreviates names
    ("J. Williams" is ambiguous -- OKC has two). Identical structure across
    NBA, NFL and MLB.

    `name` is the source's name in the status rows, and asks for its
    `last_updated` to be recorded in PUBLISHED. Pass it for anything whose
    freshness matters, which is all of them.

    `expect` checks ecrData's own metadata -- `position_id` ("OP" is superflex,
    "ALL" is one-QB) and `ranking_type_name` ("ros", "weekly", "dynasty") --
    because **the slug lies**. On 2026-10-09 every ros- URL returned
    position_id ALL regardless of the word "superflex" in it:
    ros-half-point-ppr-superflex.php is byte-for-byte the overall list. A page
    that quietly serves a different ranking than its name promises is the exact
    silent-wrong-answer this project keeps meeting, and the metadata settles it
    in one line instead of inferring it from where the quarterbacks landed.
    """
    html = fetch(url)
    i = html.find("var ecrData")
    if i == -1:
        return []
    start = html.find("{", i)
    if start == -1:
        return []
    try:
        obj, _ = json.JSONDecoder().raw_decode(html, start)
    except ValueError:
        return []

    # The page's own "last updated". A fetch can succeed, clear the row floor
    # and still hand back three-week-old numbers -- see rankings.note_published.
    if name:
        stamp = _published_date(obj)
        if stamp:
            PUBLISHED[name] = stamp

    if expect:
        wrong = {k: (obj.get(k), v) for k, v in expect.items() if obj.get(k) != v}
        if wrong:
            detail = ", ".join(f"{k}: got {got!r}, expected {want!r}"
                               for k, (got, want) in wrong.items())
            print(f"[warn] fantasypros: {url.rstrip('/').split('/')[-1]} is not "
                  f"the ranking it was configured as -- {detail}")

    rows = []
    for p in obj.get("players", []):
        rank = to_num(p.get("rank_ecr"))
        if rank is None:
            continue
        rows.append({"name": (p.get("player_name") or "").strip(),
                     "team": p.get("player_team_id"),
                     "current_rank": int(rank)})
    return rows


# -------------------------------------------------- guards and history ----


# A Google Sheet shared "anyone with the link can view" exposes each tab as CSV
# here, with no credentials at all. That is what lets rosters live in a sheet
# Kyle edits from anywhere while GitHub Actions reads them unauthenticated.
SHEET_CSV = ("https://docs.google.com/spreadsheets/d/{id}"
             "/gviz/tq?tqx=out:csv&sheet={tab}")


def sheet_grid(sheet_id: str, tab: str, fetch, max_age_hours: float = 0,
               expect: set | None = None) -> list[list[str]]:
    """One tab of a link-viewable Google Sheet, as a grid of cell text.

    `expect` is a set of column names the header must contain. Pass it whenever
    you can: a tab name that does not exist does NOT error -- Google silently
    returns the FIRST tab instead. Without this check a typo in the config
    would quietly feed the wrong sheet's data into the pipeline.
    """
    from urllib.parse import quote
    text = fetch(SHEET_CSV.format(id=sheet_id, tab=quote(tab)),
                 slug=f"sheet-{sheet_id[:10]}-{tab.lower()}",
                 max_age_hours=max_age_hours)
    if "docs.google.com/accounts" in text[:400] or text.lstrip().startswith("<"):
        print(f"[warn] sheet tab {tab!r} did not return CSV -- is the sheet "
              f"shared 'anyone with the link can view'?")
        return []
    grid = [row for row in csv.reader(io.StringIO(text))]

    if expect:
        if not grid:
            print(f"[warn] sheet tab {tab!r} is empty -- expected a header row "
                  f"with {sorted(expect)}")
            return []
        header = {str(c).strip().lower() for c in grid[0]}
        missing = {c.lower() for c in expect} - header
        if missing:
            print(f"[warn] sheet tab {tab!r} is missing column(s) "
                  f"{sorted(missing)} -- got {sorted(header)}. A tab name that "
                  f"does not exist silently returns the FIRST tab, so check the "
                  f"name as well as the columns.")
            return []
    return grid


# Last-known-good copies of every source, so one going dark does not take a
# board with it. Tracked in git, NOT in .cache: GitHub Actions evicts caches
# after 7 days of no access, and a cache miss would lose the fallback exactly
# when it is needed.
# Written into a source-status row when a column is blank BY DESIGN, so the
# Sheet distinguishes "we chose not to fetch this" from "the fetch failed".
OFF_SEASON = "out of season"

LASTGOOD_DIR = HERE / "lastgood"


def _bank_stamp(path: Path, mode: str):
    """When a last-good copy was banked, in days -- or record that it is now.

    File mtime cannot answer this in GitHub Actions. Every run is a fresh
    clone, so checkout stamps every file with the current time and a fallback
    banked three weeks ago reports as 0.0 days old -- which is exactly the
    reading the 14-day warning exists to prevent. So the moment is written
    beside the data and committed with it.

    mtime stays the fallback for a copy banked before this existed.
    """
    stamp = path.with_suffix(".banked")
    if mode == "write":
        stamp.write_text(datetime.now(timezone.utc).isoformat(timespec="seconds"),
                         encoding="utf-8")
        return None
    try:
        when = datetime.fromisoformat(stamp.read_text(encoding="utf-8").strip())
        return (datetime.now(timezone.utc) - when).total_seconds() / 86400
    except (OSError, ValueError):
        return (time.time() - path.stat().st_mtime) / 86400


def _outage_marker(path: Path, mode: str):
    """Remember, across runs, that a source is currently falling back."""
    marker = path.with_suffix(".stale")
    if mode == "open":
        if not marker.exists():
            marker.write_text(datetime.now(timezone.utc).isoformat(timespec="seconds"),
                              encoding="utf-8")
        return None
    return marker


def _recovery_note(path: Path) -> str:
    """Announce a source coming back, and say how long it was gone.

    Recovery was previously silent -- the [STALE] line simply stopped
    appearing, and `stale` in the status file went from YES to blank. That is
    the one moment worth seeing: it is when a board stops being partly
    historical, and when a seeded fallback can be retired. Hashtag's keeper
    page has been down since 2026-08-26 and this is how its return gets
    noticed without anyone watching for it.
    """
    marker = _outage_marker(path, "check")
    if not marker.exists():
        return ""
    try:
        since = datetime.fromisoformat(marker.read_text(encoding="utf-8").strip())
        days = (datetime.now(timezone.utc) - since).total_seconds() / 86400
        when = f"after {days:.1f} days"
    except (OSError, ValueError):
        when = "after an outage of unknown length"
    print(f"[RECOVERED] {path.stem}: live pull is healthy again {when} -- the "
          f"board is fully current, and any seeded fallback can go")
    marker.unlink(missing_ok=True)
    return f"recovered {when}"


def _content_stamp(path: Path, rows: list[dict]) -> float:
    """Days since this source's content last actually changed.

    The staleness guards elsewhere ask "did the fetch work?" and "what date
    does the source claim?". Neither catches a source that answers happily
    forever with numbers that stopped moving, and a source with no publish
    date has nothing to interrogate -- FantasyCalc serves no Last-Modified and
    carries no timestamp in its payload.

    So the content becomes its own witness: fingerprint it, and remember when
    the fingerprint last moved. Sources that legitimately freeze -- every MLB
    list between October and March -- simply don't opt in.
    """
    stamp = path.with_suffix(".changed")
    digest = hashlib.sha256(
        repr([sorted(r.items()) for r in rows]).encode("utf-8")).hexdigest()[:16]
    now = datetime.now(timezone.utc)
    try:
        when_s, _, prev = stamp.read_text(encoding="utf-8").strip().partition(" ")
        when = datetime.fromisoformat(when_s)
    except (OSError, ValueError):
        prev, when = "", None

    if when is None or prev != digest:
        stamp.write_text(f"{now.isoformat(timespec='seconds')} {digest}",
                         encoding="utf-8")
        return 0.0
    return (now - when).total_seconds() / 86400


def keep_vanished(rows: list[dict], sport: str, floor: int,
                  days: int = 21) -> list[dict]:
    """Yahoo's player list, plus anyone who was on the last one and is not now.

    The list is read 25 names at a time and its order moves while it is being
    read, so a weekly read can skip people. The one of 2026-12-21 had 1,068 NFL
    names instead of 1,108, without Travis Etienne or Braelon Allen, and
    whoever is not on it cannot be ranked. A name that disappears is therefore
    kept for `days`, three weekly reads; someone really gone goes after that.
    `gone` is the day he was first missed. Yahoo sports only: Fantrax sends
    MLB's pool in one piece, and there a name alone does not say who it is.
    """
    path = LASTGOOD_DIR / f"{sport}_authority.csv"
    if len(rows) < floor or not path.exists():
        return rows                       # guard_source deals with a dead list
    today = datetime.now(timezone.utc).date()
    keys, by_initial = set(), {}
    for r in rows:
        k = normalize_name(r.get("name"))
        keys.add(k)
        by_initial.setdefault(initial_key(k), []).append((k, r))
    kept = []
    for p in read_csv(path):
        k = normalize_name(p.get("name"))
        if not k or k in keys:
            continue
        if any(same_first_name(k, o) and _tokens(p.get("team")) & _tokens(r.get("team"))
               for o, r in by_initial.get(initial_key(k), []) if initial_key(k)):
            continue                      # still there, spelled another way
        since = p.get("gone") or today.isoformat()
        if (today - datetime.fromisoformat(since).date()).days <= days:
            kept.append({"name": p["name"], "team": p.get("team"),
                         "pos": p.get("pos"), "gone": since})
    if kept:
        print(f"[pool]  {len(kept)} player(s) missing from Yahoo's list, kept "
              f"from the last one: " + ", ".join(p["name"] for p in kept[:12])
              + (" ..." if len(kept) > 12 else ""))
    return rows + kept


def guard_source(rows: list[dict], sport: str, source: str, floor: int,
                 content_stale_days: int = 0) -> tuple[list[dict], dict]:
    """Bank a healthy pull; fall back to the last good one when a source dies.

    Hashtag's keeper page went from 760 rows to zero on 2026-08-28 -- returning
    HTTP 200 the whole time, just with the table gone while they reloaded their
    voting system. That took the entire NBA board down for days.

    Returns (rows, status). The status is written to output/_source_status.csv
    so a board built on stale data says so somewhere the Sheets can see, rather
    than only in a log nobody reads.

    Deliberately NOT silent: a stale source blended into a fresh board is the
    quiet-wrong-answer case, so every fallback is reported with its age.

    `content_stale_days`, when set, additionally fails a source whose payload
    has been byte-identical that long -- the frozen-but-answering case a row
    count cannot see. Left at 0 for sources that report their own publish date,
    or that are expected to sit still out of season.
    """
    path = LASTGOOD_DIR / f"{sport}_{source}.csv"
    healthy = bool(rows) and len(rows) >= floor

    if healthy:
        keys = []
        for r in rows:
            for k in r:
                if k not in keys:
                    keys.append(k)
        note = _recovery_note(path)
        write_csv(path, rows, keys)
        _bank_stamp(path, "write")
        # Opt-in: only sources that asked to be watched this way get a stamp,
        # so the repo does not fill with sidecars nobody reads.
        frozen = _content_stamp(path, rows) if content_stale_days else 0.0
        if content_stale_days and frozen >= content_stale_days:
            print(f"[STALE] {source}: {len(rows)} rows, but the numbers have "
                  f"not moved in {frozen:.1f} days. The fetch works; the data "
                  f"is frozen. Check whether the source is still being updated.")
            return rows, {"source": source, "rows": len(rows), "stale": "YES",
                          "age_days": round(frozen, 1),
                          "note": f"answering, but unchanged for {frozen:.0f}d"}
        return rows, {"source": source, "rows": len(rows), "stale": "",
                      "age_days": "", "note": note}

    prev = read_csv(path) if path.exists() else []
    if not prev:
        print(f"[warn] {source}: {len(rows)} rows (floor {floor}) and no "
              f"last-good copy to fall back on")
        return rows, {"source": source, "rows": len(rows), "stale": "",
                      "age_days": "", "note": "below floor, no fallback"}

    age = _bank_stamp(path, "read")
    print(f"[STALE] {source}: got {len(rows)} rows (floor {floor}) -- using the "
          f"last good copy, {len(prev)} rows from {age:.1f} days ago")
    if age > 14:
        print(f"[warn] {source}: that fallback is {age:.0f} days old. If the "
              f"source is not coming back, replace it rather than coasting.")
    _outage_marker(path, "open")
    return prev, {"source": source, "rows": len(prev), "stale": "YES",
                  "age_days": round(age, 1), "note": f"live pull had {len(rows)}"}


def snapshot(rows: list[dict], sport: str, kind: str,
             fieldnames: list[str] | None = None) -> Path | None:
    """Archive today's output so trends can be computed later.

    Movement -- who is rising and falling -- cannot be reconstructed after the
    fact, because every run overwrites the live file. One file per day; a
    re-run overwrites that day rather than accumulating duplicates.
    """
    if not rows:
        return None
    folder = HISTORY_DIR / kind / sport
    path = folder / f"{date.today().isoformat()}.csv"
    write_csv(path, rows, fieldnames)
    return path
