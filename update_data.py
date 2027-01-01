"""Data updater for the Sports Betting | Fantasy Sports dashboard.

Run:  python update_data.py
Needs only Python 3.11 or newer. No pip installs.

Free feeds, read on every run: ESPN, NHL, MLB, Kalshi, Shot Propz, and Action Network (share of bets and of money, about every half hour).
Paid-by-credit feeds, read only when it is worth it (see "Credit protection" below):
  ODDS_API_KEY     The Odds API: Pinnacle and FanDuel game lines, and Pinnacle, FanDuel and PrizePicks player props
  PARLAY_API_KEY   ParlayAPI: every PrizePicks prop, FanDuel props, and 24-hour game line movement
  FORCE_REFRESH    "true" reads both at once, whatever the time or budget
The keys come from the environment (GitHub Secrets) and are never written to a file or printed.

It writes two files next to itself:
  data.json     everything the website reads, with a last_updated UTC time
  history.json  a cache: finished games, the last odds, credit use, and the last day of prices for the movement arrows

Every feed is wrapped in try/except: if one is down, the others still update and the website shows which one failed.
"""
import csv, io, json, os, re, time, math, html, difflib, functools, unicodedata, collections, urllib.request, urllib.error, urllib.parse
import datetime as dt
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
NOW = dt.datetime.now(dt.timezone.utc)
AGENT = {"User-Agent": "sports-dashboard/1.0", "Accept": "application/json, text/html"}
ESPN = ["https://site.api.espn.com/apis/site/v2/sports/", "https://site.web.api.espn.com/apis/site/v2/sports/"]
LEAGUE = {"NFL": "football/nfl", "NBA": "basketball/nba", "NHL": "hockey/nhl", "MLB": "baseball/mlb"}
SEASON = {"NFL": ((9, 1), (1, 15)), "NBA": ((10, 15), (4, 20)), "NHL": ((9, 28), (4, 25)), "MLB": ((3, 20), (10, 5))}  # regular season window
AHEAD = {"NFL": 7, "NBA": 2, "NHL": 2, "MLB": 2}  # days of upcoming games to show
FLEX, POWER = .5434, .5774

# The numbers kept for each player and game. S is every skater, hitter and player; G is goalies and pitchers,
# K is kickers and D is NFL defenders. When this list changes, raise CACHE so the season is read again once.
CACHE = 5
COL = {
    "NBA": {"S": ["pts", "fg3", "fgm", "fga", "ftm", "fta", "reb", "ast", "stl", "blk", "tov", "fg3a", "oreb", "dreb", "pf"]},
    "NHL": {"S": ["g", "a", "ppp", "sog", "hit", "blk", "pm", "toi", "fow", "pptoi"], "G": ["w", "ga", "sv", "so"]},
    "NFL": {"S": ["py", "ptd", "int", "ry", "rtd", "rec", "recy", "retd", "fl", "cmp", "att", "tgt", "car", "lrec", "lrush", "two", "frtd"], "K": ["fg", "xp", "fg40", "fg50", "fgx", "xpx"], "D": ["tkl", "solo", "sack"]},
    "MLB": {"S": ["ab", "h", "r", "hr", "rbi", "sb", "bb", "k", "tb", "dbl", "tpl"], "G": ["outs", "h", "er", "bb", "k", "w", "l", "sv", "st", "qs"]},
}
# key: (label, player kind, {stat: weight}, names other sites use, Kalshi series)
MARKETS = {
    "NBA": {
        "pts": ("Points", "S", {"pts": 1}, ["points", "pts"], "KXNBAPTS"),
        "reb": ("Rebounds", "S", {"reb": 1}, ["rebounds", "rebs", "reb"], "KXNBAREB"),
        "ast": ("Assists", "S", {"ast": 1}, ["assists", "asts", "ast"], "KXNBAAST"),
        "fg3": ("3-Pointers", "S", {"fg3": 1}, ["3-pt made", "3-pointers made", "made threes", "threes", "3pm", "3-pointers"], "KXNBA3PT"),
        "pra": ("Pts+Rebs+Asts", "S", {"pts": 1, "reb": 1, "ast": 1}, ["pts+rebs+asts", "points+rebounds+assists", "pra"], "KXNBAPRA"),
        "pr": ("Pts+Rebs", "S", {"pts": 1, "reb": 1}, ["pts+rebs", "points+rebounds"], "KXNBAPR"),
        "pa": ("Pts+Asts", "S", {"pts": 1, "ast": 1}, ["pts+asts", "points+assists"], "KXNBAPA"),
        "ra": ("Rebs+Asts", "S", {"reb": 1, "ast": 1}, ["rebs+asts", "rebounds+assists"], "KXNBARA"),
        "stl": ("Steals", "S", {"stl": 1}, ["steals"], "KXNBASTL"),
        "blk": ("Blocks", "S", {"blk": 1}, ["blocked shots", "blocks"], "KXNBABLK"),
        "stk": ("Blks+Stls", "S", {"stl": 1, "blk": 1}, ["blks+stls", "steals+blocks", "blocks+steals"], "KXNBASTOCK"),
        "tov": ("Turnovers", "S", {"tov": 1}, ["turnovers"], None),
        "fs": ("Fantasy score", "S", {"pts": 1, "reb": 1.2, "ast": 1.5, "stl": 3, "blk": 3, "tov": -1}, ["fantasy score", "fantasy points"], None),
        "fgm": ("Shots made", "S", {"fgm": 1}, ["fg made", "field goals made", "field goals"], None),
        "fga": ("Shots attempted", "S", {"fga": 1}, ["fg attempted", "field goals attempted"], None),
        "fg3a": ("3-pointers attempted", "S", {"fg3a": 1}, ["3-pt attempted", "3-pointers attempted", "threes attempted"], None),
        "fg2m": ("2-pointers made", "S", {"fgm": 1, "fg3": -1}, ["two pointers made", "2-pt made"], None),
        "fg2a": ("2-pointers attempted", "S", {"fga": 1, "fg3a": -1}, ["two pointers attempted", "2-pt attempted"], None),
        "ftm": ("Free throws made", "S", {"ftm": 1}, ["free throws made", "frees made"], None),
        "fta": ("Free throws attempted", "S", {"fta": 1}, ["free throws attempted", "frees attempts"], None),
        "oreb": ("Offensive rebounds", "S", {"oreb": 1}, ["offensive rebounds"], None),
        "dreb": ("Defensive rebounds", "S", {"dreb": 1}, ["defensive rebounds"], None),
        "pf": ("Fouls", "S", {"pf": 1}, ["personal fouls", "fouls"], None),
    },
    "NHL": {
        "sog": ("Shots on goal", "S", {"sog": 1}, ["shots on goal", "sog", "shots"], None),
        "pts": ("Points", "S", {"g": 1, "a": 1}, ["points", "pts"], "KXNHLPTS"),
        "g": ("Goals", "S", {"g": 1}, ["goals"], "KXNHLGOAL"),
        "a": ("Assists", "S", {"a": 1}, ["assists"], "KXNHLAST"),
        "ppp": ("Power-play points", "S", {"ppp": 1}, ["power play points", "pp points"], None),
        "hit": ("Hits", "S", {"hit": 1}, ["hits"], None),
        "blk": ("Blocked shots", "S", {"blk": 1}, ["blocked shots", "blocks"], None),
        "toi": ("Time on ice", "S", {"toi": 1}, ["time on ice", "toi", "ice time"], None),
        "fs": ("Skater fantasy score", "S", {"g": 6, "a": 4, "sog": 1, "hit": .5, "blk": 1, "ppp": .5}, ["skater fantasy score", "fantasy score", "fantasy points"], None),
        "fow": ("Faceoffs won", "S", {"fow": 1}, ["faceoffs won", "face offs won"], None),
        "pm": ("Plus/minus", "S", {"pm": 1}, ["plus/minus"], None),
        "sv": ("Saves", "G", {"sv": 1}, ["goalie saves", "saves"], "KXNHLSAVE"),
        "ga": ("Goals against", "G", {"ga": 1}, ["goals allowed", "goals against"], None),
    },
    "NFL": {
        "py": ("Passing yards", "S", {"py": 1}, ["pass yards", "passing yards", "pass yds"], "KXNFLPASSYDS"),
        "ptd": ("Passing TDs", "S", {"ptd": 1}, ["pass tds", "passing tds", "passing touchdowns"], "KXNFLPASSTDS"),
        "cmp": ("Completions", "S", {"cmp": 1}, ["pass completions", "completions"], "KXNFLPASSCOMP"),
        "att": ("Pass attempts", "S", {"att": 1}, ["pass attempts", "passing attempts"], "KXNFLPASSATT"),
        "int": ("Interceptions", "S", {"int": 1}, ["int", "interceptions", "interceptions thrown"], "KXNFLPASSINT"),
        "ry": ("Rushing yards", "S", {"ry": 1}, ["rush yards", "rushing yards", "rush yds"], "KXNFLRSHYDS"),
        "car": ("Rush attempts", "S", {"car": 1}, ["rush attempts", "rushing attempts", "carries"], "KXNFLRSHATT"),
        "recy": ("Receiving yards", "S", {"recy": 1}, ["receiving yards", "rec yards", "receiving yds"], "KXNFLRECYDS"),
        "rec": ("Receptions", "S", {"rec": 1}, ["receptions"], "KXNFLREC"),
        "tgt": ("Targets", "S", {"tgt": 1}, ["rec targets", "targets"], None),
        "rry": ("Rush+Rec yards", "S", {"ry": 1, "recy": 1}, ["rush+rec yds", "rush+rec yards", "rushing+receiving yards"], "KXNFLRRYDS"),
        "fs": ("Fantasy score", "S", {"py": .04, "ptd": 4, "int": -1, "ry": .1, "rtd": 6, "rec": 1, "recy": .1, "retd": 6, "fl": -1, "two": 2, "frtd": 6}, ["fantasy score", "fantasy points"], None),
        "kfs": ("Kicker fantasy score", "K", {"fg": 3, "fg40": 1, "fg50": 2, "xp": 1, "fgx": -1, "xpx": -1}, ["kicker fantasy score"], None),
        "pry": ("Pass+Rush yards", "S", {"py": 1, "ry": 1}, ["pass+rush yds", "pass+rush yards"], None),
        "rrtd": ("Rush+Rec TDs", "S", {"rtd": 1, "retd": 1}, ["rush+rec tds", "rush+reception tds", "anytime tds", "anytime td"], None),
        "lrec": ("Longest reception", "S", {"lrec": 1}, ["longest reception", "longest rec"], None),
        "lrush": ("Longest rush", "S", {"lrush": 1}, ["longest rush"], None),
        "kp": ("Kicking points", "K", {"fg": 3, "xp": 1}, ["kicking points"], None),
        "fg": ("Field goals made", "K", {"fg": 1}, ["fg made", "field goals made", "field goals"], None),
        "xp": ("Extra points made", "K", {"xp": 1}, ["xp made", "extra points made", "pat made", "pats"], None),
        "tkl": ("Tackles+Assists", "D", {"tkl": 1}, ["tackles+assists", "tackles+ast", "total tackles"], None),
        "solo": ("Solo tackles", "D", {"solo": 1}, ["solo tackles"], None),
        "sack": ("Sacks", "D", {"sack": 1}, ["sacks"], None),
    },
    "MLB": {
        "h": ("Hits", "S", {"h": 1}, ["hits"], "KXMLBHIT"),
        "tb": ("Total bases", "S", {"tb": 1}, ["total bases"], "KXMLBTB"),
        "hr": ("Home runs", "S", {"hr": 1}, ["home runs"], "KXMLBHR"),
        "r": ("Runs", "S", {"r": 1}, ["runs"], None),
        "rbi": ("RBIs", "S", {"rbi": 1}, ["rbis", "rbi"], "KXMLBRBI"),
        "hrr": ("Hits+Runs+RBIs", "S", {"h": 1, "r": 1, "rbi": 1}, ["hits+runs+rbis", "h+r+rbi"], "KXMLBHRR"),
        "fs": ("Hitter fantasy score", "S", {"h": 3, "dbl": 2, "tpl": 5, "hr": 7, "r": 2, "rbi": 2, "bb": 2, "sb": 5}, ["hitter fantasy score", "batter fantasy score"], None),
        "1b": ("Singles", "S", {"h": 1, "dbl": -1, "tpl": -1, "hr": -1}, ["singles"], None),
        "dbl": ("Doubles", "S", {"dbl": 1}, ["doubles"], None),
        "sb": ("Stolen bases", "S", {"sb": 1}, ["stolen bases"], None),
        "bb": ("Walks", "S", {"bb": 1}, ["walks", "hitter walks", "batter walks"], None),
        "hk": ("Hitter strikeouts", "S", {"k": 1}, ["hitter strikeouts", "batter strikeouts"], None),
        "pfs": ("Pitcher fantasy score", "G", {"w": 6, "qs": 4, "er": -3, "k": 3, "outs": 1}, ["pitcher fantasy score"], None),
        "ha": ("Hits allowed", "G", {"h": 1}, ["hits allowed", "pitcher hits allowed"], None),
        "bba": ("Walks allowed", "G", {"bb": 1}, ["walks allowed", "pitcher walks"], None),
        "k": ("Pitcher strikeouts", "G", {"k": 1}, ["pitcher strikeouts", "strikeouts", "strikeouts thrown"], "KXMLBKS"),
        "outs": ("Pitching outs", "G", {"outs": 1}, ["pitching outs", "outs recorded"], "KXMLBOUTS"),
        "er": ("Earned runs", "G", {"er": 1}, ["earned runs allowed", "earned runs"], None),
    },
}
# PrizePicks fantasy scores (fs, kfs, pfs) use PrizePicks' own weights, written out above.
# Props no sportsbook prices, so they are rated from the player's own game logs.
OWN = {"NBA": {"fs", "fgm", "fga", "fg3a", "fg2m", "fg2a", "ftm", "fta", "oreb", "dreb", "pf"}, "NHL": {"toi", "fs", "hit", "fow", "pm"},
       "NFL": {"fs", "kfs", "rrtd", "tgt", "fg", "xp"}, "MLB": {"fs", "pfs"}}
GAME_SERIES = {"NFL": "KXNFLGAME", "NBA": "KXNBAGAME", "NHL": "KXNHLGAME", "MLB": "KXMLBGAME"}
GAME_KINDS = {"ml": "GAME", "spread": "SPREAD", "total": "TOTAL"}  # the endings of Kalshi's game series
# Kalshi's team codes where they differ from ESPN's
KTEAM = {"NFL": {"JAX": "JAC", "WSH": "WAS"}, "NBA": {"GS": "GSW", "NO": "NOP", "NY": "NYK", "SA": "SAS", "UTAH": "UTA", "WSH": "WAS"}, "NHL": {}, "MLB": {"ARI": "AZ", "CHW": "CWS"}}

# ---- Credit protection ----
PEAK = lambda h: h >= 20 or h < 2   # UTC hours when the paid feeds may run by themselves: 3 PM to 9 PM US Eastern (winter time)
PEAK_HOURS = 6
RESERVE = {"odds": 15, "parlay": 20}   # credits never spent by the schedule, so a manual refresh still works at the end of the month
MANUAL_PROPS = 20                      # most prop credits one manual refresh may take from The Odds API, on top of 3 for each sport's game lines
BOOK_AGE = 4 * 3600                    # a sportsbook price older than this is no longer used to judge a line
KEYS = {"odds": os.environ.get("ODDS_API_KEY", "").strip(), "parlay": os.environ.get("PARLAY_API_KEY", "").strip()}
FORCE = os.environ.get("FORCE_REFRESH", "").strip().lower() == "true"
APISPORT = {"NFL": "americanfootball_nfl", "NBA": "basketball_nba", "NHL": "icehockey_nhl", "MLB": "baseball_mlb"}
# What both services call each prop, most useful first. The Odds API charges one credit for each prop of each game.
APIPROP = {
    "NBA": {"pts": "player_points", "reb": "player_rebounds", "ast": "player_assists", "pra": "player_points_rebounds_assists", "fg3": "player_threes", "pr": "player_points_rebounds",
            "pa": "player_points_assists", "ra": "player_rebounds_assists", "stl": "player_steals", "blk": "player_blocks", "stk": "player_blocks_steals", "tov": "player_turnovers", "fs": "player_fantasy_points"},
    "NHL": {"sog": "player_shots_on_goal", "pts": "player_points", "a": "player_assists", "g": "player_goals", "sv": "player_total_saves", "blk": "player_blocked_shots", "ppp": "player_power_play_points", "hit": "player_hits", "toi": "player_time_on_ice", "fow": "player_faceoffs_won"},
    "NFL": {"recy": "player_reception_yds", "ry": "player_rush_yds", "py": "player_pass_yds", "rec": "player_receptions", "cmp": "player_pass_completions", "att": "player_pass_attempts",
            "car": "player_rush_attempts", "ptd": "player_pass_tds", "int": "player_pass_interceptions", "rry": "player_rush_reception_yds",
            "pry": "player_pass_rush_yds", "lrec": "player_reception_longest", "lrush": "player_rush_longest", "kp": "player_kicking_points", "tkl": "player_tackles_assists", "solo": "player_solo_tackles", "sack": "player_sacks"},
    "MLB": {"k": "pitcher_strikeouts", "h": "batter_hits", "tb": "batter_total_bases", "hrr": "batter_hits_runs_rbis", "outs": "pitcher_outs", "er": "pitcher_earned_runs", "hr": "batter_home_runs", "r": "batter_runs_scored", "rbi": "batter_rbis", "fs": "batter_fantasy_score",
            "1b": "batter_singles", "dbl": "batter_doubles", "sb": "batter_stolen_bases", "bb": "batter_walks", "hk": "batter_strikeouts", "ha": "pitcher_hits_allowed", "bba": "pitcher_walks"},
}
# PrizePicks props The Odds API sells and no sportsbook has. They are bought first, but only when ParlayAPI did not bring them.
NICHE = {"NBA": ["fs"], "NHL": ["toi"], "NFL": [], "MLB": ["fs"]}

# Props The Odds API also sells at other lines, as a separate market with _alternate on the end. FanDuel lists NHL points and assists only there.
ALTERNATE = {"NBA": {"pts", "reb", "ast", "pra", "fg3", "pr", "pa", "ra", "stl", "blk", "tov"}, "NHL": {"sog", "pts", "a", "blk", "sv", "ppp"},
             "NFL": {"recy", "ry", "py", "rec", "cmp", "att", "car", "ptd", "int", "rry", "pry", "lrec", "lrush", "kp", "tkl", "solo", "sack"}, "MLB": {"k", "h", "tb", "hrr", "outs", "er", "hr", "r", "rbi", "1b", "dbl", "bb", "hk", "ha", "bba"}}
ALT_ONLY = {"NHL": {"pts", "a"}}
NO_PINNACLE = {"NBA": {"pr", "pa", "ra", "stk", "tov"}}  # Pinnacle does not price these, so they are only bought where FanDuel is missing
ONE_SIDED = 1.07  # a price with no other side to compare it with: about this much of it is FanDuel's margin

status = {}  # feed: {ok, note, at}


def note(feed, ok, text):
    for k in KEYS.values():  # an error message must never carry a key
        text = text.replace(k, "***") if k else text
    status[feed] = {"ok": bool(ok), "note": text, "at": stamp()}
    print(("ok    " if ok else "FAILED"), feed + ":", text, flush=True)


def stamp():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get(url, headers=AGENT, tries=3, raw=False, wait=2):
    """Download one page. Raises after the last try."""
    for n in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
                body = r.read()
            return body.decode("utf-8", "replace") if raw else json.loads(body)
        except urllib.error.HTTPError as e:
            if e.code in (400, 401, 403, 404, 406) or n == tries - 1:
                raise
            time.sleep(wait * (n + 1) * (3 if e.code == 429 else 1))
        except (OSError, ValueError):
            if n == tries - 1:
                raise
            time.sleep(wait * (n + 1))


def espn(path):
    """ESPN serves the same feed from two addresses. Try the second when the first fails."""
    try:
        return get(ESPN[0] + path, tries=2)
    except (OSError, ValueError):
        return get(ESPN[1] + path, tries=2)


def num(x, i=0):
    """First (or i-th) number in '7-15', '26/41', '1,204' or '12'."""
    try:
        v = float(re.split(r"(?<=\d)[-/]", str(x).replace(",", ""))[i])
        return int(v) if v == int(v) else v
    except (ValueError, IndexError):
        return 0


def minutes(x):
    q = str(x or "0:0").split(":")
    return round(int(q[0]) + int(q[1]) / 60, 1) if len(q) == 2 and q[0].isdigit() and q[1].isdigit() else 0


# Short first names and the long form they are filed under. index.html has the same list.
NICK = {short: full for full, shorts in {
    "nicholas": "nic nick nicolas nikolas", "alexander": "alex alexandre aleksander", "matthew": "matt", "mitchell": "mitch", "cameron": "cam", "michael": "mike", "joshua": "josh", "christopher": "chris",
    "daniel": "dan danny", "zachary": "zach zack zac", "jacob": "jake", "benjamin": "ben", "samuel": "sam", "anthony": "tony", "gregory": "greg", "jonathan": "jon johnny", "joseph": "joe", "william": "will bill",
    "robert": "rob bob bobby robbie", "patrick": "pat", "thomas": "tom tommy", "timothy": "tim", "maxim": "max maxime", "gabriel": "gabe", "nathaniel": "nate nathan", "kenneth": "ken kenny", "edward": "ed eddie",
    "steven": "steve stephen", "vincent": "vince vinnie", "theodore": "teddy", "marquise": "hollywood", "herbert": "herb", "ronald": "ron ronnie", "yegor": "egor", "evgeny": "evgeni evgenii", "dmitri": "dmitry dmitriy"}.items() for short in shorts.split()}


def clean(n):
    """One spelling for a name: no accents, dots, Jr. or III, 'P.J.' and 'P. J.' as 'pj', and long first names for short ones."""
    n = re.sub(r"\(.*?\)", " ", unicodedata.normalize("NFKD", n or "").encode("ascii", "ignore").decode().lower()).replace("-", " ")
    w = re.sub(r"\b(jr|sr|ii|iii|iv)\b|[^a-z ]", "", n).split()
    while len(w) > 2 and len(w[0]) <= 2 and len(w[1]) == 1:
        w[:2] = [w[0] + w[1]]
    return " ".join([NICK.get(w[0], w[0]), *w[1:]]) if w else ""


def alike(a, b):
    """Two cleaned names that are most likely one player: the same last name, and first names that start alike or nearly match."""
    a, b = a.split(), b.split()
    if len(a) < 2 or len(b) < 2 or a[-1] != b[-1] or a[0][0] != b[0][0]:
        return False
    x, y = sorted((a[0], b[0]), key=len)
    return y.startswith(x[:3]) or difflib.SequenceMatcher(None, x, y).ratio() >= .75


WORD = {"pts": "points", "rebs": "rebounds", "reb": "rebounds", "asts": "assists", "ast": "assists", "yds": "yards", "blks": "blocks", "stls": "steals", "tds": "td", "touchdowns": "td", "passing": "pass", "rushing": "rush",
        "receiving": "rec", "reception": "rec", "receptions": "rec", "attempts": "att", "attempted": "att", "face": "faceoffs", "offs": "", "threes": "3", "three": "3", "goalie": "", "made3": "3", "pt": "", "pointers": "", "two": "2", "and": "", "plus": "", "player": "", "batter": "hitter", "o": "", "u": ""}


def words(name):
    """One spelling for a prop name, whatever the site calls it: 'player_pts_rebs' and 'Points+Rebounds' come out the same."""
    return " ".join(sorted(filter(None, (WORD.get(w, w) for w in re.findall(r"[a-z]+|\d+", (name or "").lower())))))


NAMES = {L: {words(n): k for k, m in M.items() for n in [m[0], *m[3]]} for L, M in MARKETS.items()}
CODES = {L: {v: k for k, v in M.items()} for L, M in APIPROP.items()}


def stat_of(L, name):
    name = re.sub(r"_(alternate|alt)$|^(alternate|alt)_", "", name or "", flags=re.I)
    return CODES[L].get(name) or NAMES[L].get(words(name))


def when(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def us_day(s):
    """The US calendar day of a UTC start time, so a late game is not counted as the next day."""
    return (when(s) - dt.timedelta(hours=6)).date().isoformat()


def ktag(g):
    """How Kalshi's event names spell this game: its US date, then both teams."""
    k = KTEAM[g["sport"]]
    a, h = k.get(g["away"], g["away"]), k.get(g["home"], g["home"])
    return dt.date.fromisoformat(us_day(g["start"])).strftime("%y%b%d").upper(), (a + h, h + a)


def same_game(g, ev):
    day, ends = ktag(g)
    return ev.startswith(day) and ev.endswith(ends)


def odds_of(p):
    """American odds for a probability from 0 to 1."""
    p = min(.995, max(.005, p))
    return round(-100 * p / (1 - p)) if p >= .5 else round(100 * (1 - p) / p)


def implied(o):
    return None if not o else 100 / (o + 100) if o > 0 else -o / (100 - o)


# ---------------------------------------------------------------- season box scores
def season_of(L):
    """Year the current season began. A new season takes over after three weeks, when it has enough games."""
    (m, d), _ = SEASON[L]
    start = dt.date(NOW.year, m, d)
    return NOW.year if NOW.date() >= start + dt.timedelta(21) else NOW.year - 1


# Appearances cut short by an injury or a blowout. They are left out of the averages and of the ±, so they can't make a line look too high.
FULL = {"QB": 12, "RB": 4, "SNAPS": .35, "NBA": 15, "NHL": 8, "NHLG": 30, "PA": 2, "OUTS": 9}


def partial(L, kind, pos, row, snaps=None):
    """Whether a game in the log was only part of a game. row: [day, away, opponent, usage, every stat]. snaps: share of the offense's plays."""
    at = lambda k: row[4 + COL[L][kind].index(k)]
    if L == "NBA":
        return row[3] < FULL["NBA"]
    if L == "NHL":
        return row[3] < FULL["NHLG" if kind == "G" else "NHL"]
    if L == "MLB":
        return row[3] < FULL["PA"] if kind == "S" else bool(at("st")) and at("outs") < FULL["OUTS"]
    if kind != "S":
        return False
    if pos == "QB":
        return at("att") < FULL["QB"]
    if pos == "RB":  # a back who catches passes all day can have three carries, so a real share of the snaps also counts
        return at("car") < FULL["RB"] and (snaps is None or snaps < FULL["SNAPS"])
    return snaps is not None and snaps < FULL["SNAPS"]


def blank(L, year):
    return {"v": CACHE, "year": year, "ids": [], "last": None, "n": {}, "al": {}, "teams": {}, "p": {}, "pen": {}, "pos": {}, "posday": None}


def add_player(S, L, pid, name, team, pos, kind, row):
    p = S["p"].setdefault(pid, {"n": name, "k": kind, "c": {}, "s": None, "g": []})
    p["n"], p["t"] = name, team
    p["c"][pos] = p["c"].get(pos, 0) + 1
    p["g"].append(row)
    made = S.setdefault("made", {}).setdefault(team, {}).setdefault(kind, [0] * (len(row) - 4))  # the whole team's own numbers
    for i, x in enumerate(row[4:]):
        made[i] = round(made[i] + x, 1)
    for k in ("s", "x") if L != "NFL" and partial(L, kind, pos, row) else ("s",):  # s: the whole season, x: its partial games
        s = p.get(k) or [0] * (len(row) - 2)  # games, usage, then every stat
        p[k] = [round(a + b, 1) for a, b in zip(s, [1] + row[3:])]
    most = 45 if L == "MLB" else 90  # nothing older changes a projection, but a whole season is kept for head-to-head
    if len(p["g"]) > most:
        p["g"] = p["g"][-most:]


def add_allowed(S, opp, pos, vec):
    a = S["al"].setdefault(opp, {}).setdefault(pos, [0] * len(vec))
    for i, x in enumerate(vec):
        a[i] = round(a[i] + x, 1)


MAJOR = re.compile(r"maj|misconduct|fight|instig|aggressor|^PS-|failed shot|^\d+$|^penalty$", re.I)
NOT_PENALTY = {"faceoff", "stoppage", "hit", "giveaway", "takeaway", "period-start", "period-end", "game-end", "delayed-penalty", "shootout-complete", "failed-shot-attempt", "challenge", "shot-on-goal", "shot-missed", "shot-blocked", "goal"}
DEFENSE = {"LB": "LB", "ILB": "LB", "OLB": "LB", "MLB": "LB", "CB": "DB", "S": "DB", "FS": "DB", "SS": "DB", "DB": "DB", "DE": "DL", "DT": "DL", "NT": "DL", "DL": "DL"}
OUTFIELD = {"LF": "OF", "CF": "OF", "RF": "OF"}


def add_game(L, S, j):
    """Fold one finished ESPN box score into the season."""
    c = j["header"]["competitions"][0]
    day = us_day(c["date"])
    T = {t["team"]["id"]: dict(a=t["team"]["abbreviation"], n=t["team"]["displayName"], home=t["homeAway"] == "home", score=num(t.get("score")), won=bool(t.get("winner"))) for t in c["competitors"]}
    boxes = j.get("boxscore", {}).get("players", [])
    if len(T) != 2 or len(boxes) != 2:
        return False
    other = {a: b for a, b in (list(T), list(T)[::-1])}
    for t in T:  # points scored and allowed, for the team side of the game grades
        x = S.setdefault("res", {}).setdefault(T[t]["a"], [0, 0, 0, 0, 0, 0])
        x[0], x[1], x[2] = x[0] + T[t]["score"], x[1] + T[other[t]]["score"], x[2] + 1
        if T[t]["home"]:  # runs or points in home games, by both teams: how much the building adds
            x[3], x[4] = x[3] + T[t]["score"] + T[other[t]]["score"], x[4] + 1
        else:
            x[5] += T[t]["score"] + T[other[t]]["score"]
    plays = j.get("plays", [])
    ppp = collections.Counter()
    if L == "NHL":
        for p in plays:
            if p.get("scoringPlay") and p.get("strength", {}).get("abbreviation") == "power-play" and p["period"]["number"] < 5:
                for a in p.get("participants", []):
                    if a.get("type") in ("scorer", "assister"):
                        ppp[a["athlete"]["id"]] += 1
            kind = p["type"].get("abbreviation") or ""
            tid, who = (p.get("team") or {}).get("id"), [(a.get("athlete") or {}).get("id") for a in p.get("participants", [])]
            if tid in T and who and kind not in NOT_PENALTY and not MAJOR.search(kind):
                S["pen"].setdefault(T[tid]["a"], [0, 0])[0] += 1
                S["pen"].setdefault(T[other[tid]]["a"], [0, 0])[1] += 1
                if len(who) > 1 and who[1]:
                    S.setdefault("drawn", {})[who[1]] = S.setdefault("drawn", {}).get(who[1], 0) + 1
    hitters = []
    for box in boxes:
        tid = box["team"]["id"]
        t, o = T[tid], T[other[tid]]
        S["teams"][t["a"]] = t["n"]
        S["n"][t["a"]] = S["n"].get(t["a"], 0) + 1
        head = [day, int(not t["home"]), o["a"]]
        nfl = {}
        goalies = []
        for s in box["statistics"]:
            for x in s.get("athletes", []):
                if not x.get("stats"):
                    continue
                a = x["athlete"]
                pid, name = a["id"], a["displayName"]
                pos = ((x.get("position") if L == "MLB" else None) or a.get("position") or {}).get("abbreviation")
                v = dict(zip((s.get("names") if L == "NHL" else None) or s.get("keys") or s.get("names") or [], x["stats"]))
                if L == "NBA":
                    mins = num(v.get("minutes"))
                    if not mins or not pos:
                        continue
                    pos = {"PG": "G", "SG": "G", "SF": "F", "PF": "F"}.get(pos, pos)
                    fg, th, ft = v.get("fieldGoalsMade-fieldGoalsAttempted"), v.get("threePointFieldGoalsMade-threePointFieldGoalsAttempted"), v.get("freeThrowsMade-freeThrowsAttempted")
                    vec = [num(v.get("points")), num(th), num(fg), num(fg, 1), num(ft), num(ft, 1)] + [num(v.get(k)) for k in ("rebounds", "assists", "steals", "blocks", "turnovers")] + [num(th, 1)] + [num(v.get(k)) for k in ("offensiveRebounds", "defensiveRebounds", "fouls")]
                    if pos in ("G", "F", "C"):
                        add_player(S, L, pid, name, t["a"], pos, "S", head + [mins] + vec)
                        add_allowed(S, o["a"], pos, vec)
                elif L == "NHL":
                    toi = minutes(v.get("timeOnIce"))
                    if pos == "G":
                        if toi:
                            goalies.append((toi, pid, name, v))
                    elif pos in ("C", "LW", "RW", "D"):
                        vec = [num(v.get("goals")), num(v.get("assists")), ppp[pid], num(v.get("shotsTotal")), num(v.get("hits")), num(v.get("blockedShots")), num(v.get("plusMinus")), toi, num(v.get("faceoffsWon")), minutes(v.get("powerPlayTimeOnIce"))]
                        add_player(S, L, pid, name, t["a"], pos, "S", head + [toi] + vec)
                        add_allowed(S, o["a"], pos, vec)
                elif L == "NFL":
                    r = nfl.setdefault(pid, [name] + [0] * 17)
                    k = s.get("name")
                    if k == "kicking":
                        fg, xp = v.get("fieldGoalsMade/fieldGoalAttempts"), v.get("extraPointsMade/extraPointAttempts")
                        vec = [num(fg), num(xp), 0, 0, num(fg, 1) - num(fg), num(xp, 1) - num(xp)]
                        for q in j.get("scoringPlays", []):
                            m = re.match(re.escape(name) + r" (\d+) Yd Field Goal", q.get("text") or "")
                            if m and int(m.group(1)) >= 40:
                                vec[3 if int(m.group(1)) >= 50 else 2] += 1
                        add_player(S, L, "k" + pid, name, t["a"], "K", "K", head + [num(fg, 1)] + vec)
                        add_allowed(S, o["a"], "K", vec)
                    elif k == "defensive" and S["pos"].get(pid) in DEFENSE:
                        vec = [num(v.get("totalTackles")), num(v.get("soloTackles")), num(v.get("sacks"))]
                        add_player(S, L, "d" + pid, name, t["a"], DEFENSE[S["pos"][pid]], "D", head + [vec[0]] + vec)
                        add_allowed(S, o["a"], DEFENSE[S["pos"][pid]], vec)
                    if k == "passing":
                        r[1], r[2], r[3] = num(v.get("passingYards")), num(v.get("passingTouchdowns")), num(v.get("interceptions"))
                        r[10], r[11] = num(v.get("completions/passingAttempts")), num(v.get("completions/passingAttempts"), 1)
                    elif k == "rushing":
                        r[4], r[5], r[13] = num(v.get("rushingYards")), num(v.get("rushingTouchdowns")), num(v.get("rushingAttempts"))
                        r[15] = num(v.get("longRushing"))
                    elif k == "receiving":
                        r[6], r[7], r[8], r[12] = num(v.get("receptions")), num(v.get("receivingYards")), num(v.get("receivingTouchdowns")), num(v.get("receivingTargets"))
                        r[14] = num(v.get("longReception"))
                    elif k == "fumbles":
                        r[9] = num(v.get("fumblesLost"))
                    elif k in ("kickReturns", "puntReturns"):
                        r[8] += num(v.get("kickReturnTouchdowns")) + num(v.get("puntReturnTouchdowns"))
                elif s.get("type") == "batting":
                    pos = OUTFIELD.get(pos, pos)
                    ab, h, hr, bb = num(v.get("atBats")), num(v.get("hits")), num(v.get("homeRuns")), num(v.get("walks"))
                    if pos in ("P", None) or ab + bb == 0:
                        continue
                    vec = [ab, h, num(v.get("runs")), hr, num(v.get("RBIs")), 0, bb, num(v.get("strikeouts")), h + 3 * hr, 0, 0]
                    hitters.append((tid, a.get("lastName") or name.split(" ", 1)[-1], name, vec, pid, t["a"], pos, head + [ab + bb], o["a"]))
                elif s.get("type") == "pitching":
                    ip = str(v.get("fullInnings.partInnings") or "0").split(".")
                    outs = 3 * num(ip[0]) + (num(ip[1]) if len(ip) > 1 else 0)
                    dec = " ".join(q.get("text", "") for q in x.get("notes") or [])
                    first = bool(x.get("starter"))
                    vec = [outs, num(v.get("hits")), num(v.get("earnedRuns")), num(v.get("walks")), num(v.get("strikeouts")), int(dec.startswith("W")), int(dec.startswith("L")), int(dec.startswith("S")), int(first), int(first and outs >= 18 and num(v.get("earnedRuns")) <= 3)]
                    add_player(S, L, "p" + pid, name, t["a"], "SP" if first else "RP", "G", head + [round(outs / 3, 1)] + vec)
                    if first:
                        add_allowed(S, o["a"], "SP", vec)
        for q in j.get("scoringPlays", []) if nfl else []:  # two-point tries and recovered fumbles are only in the text
            text = q.get("text") or ""
            two = re.search(r"\(([^()]*?) for Two-Point Conversion\)", text)
            own = "Fumble Recovery (Own)" in (q.get("type") or {}).get("text", "") and not re.search(r"\bRun\b|\bRush\b|pass", text)
            for r in nfl.values():
                r[16] += bool(two and re.search(re.escape(r[0]) + r"\b", two.group(1)))
                r[17] += bool(own and text.startswith(r[0] + " "))
        for pid, r in nfl.items():
            pos = S["pos"].get(pid)
            if pos in ("QB", "RB", "WR", "TE") and any(r[1:]):
                add_player(S, L, pid, r[0], t["a"], pos, "S", head + [r[12] + r[13] + (r[11] if pos == "QB" else 0)] + r[1:])
                add_allowed(S, o["a"], pos, r[1:])
        for toi, pid, name, v in sorted(goalies, key=lambda g: -g[0]):
            lead = toi == max(g[0] for g in goalies)
            vec = [int(lead and t["score"] > o["score"]), num(v.get("goalsAgainst")), num(v.get("saves")), int(o["score"] == 0 and toi >= 55)]
            add_player(S, L, pid, name, t["a"], "G", "G", head + [toi] + vec)
            add_allowed(S, o["a"], "G", vec)
    if L == "MLB":
        extra_bases(j, hitters)
        for _, _, name, vec, pid, team, pos, head, opp in hitters:
            add_player(S, L, pid, name, team, pos, "S", head + vec)
            if pos not in ("PH", "PR"):
                add_allowed(S, opp, pos, vec)
    return True


def extra_bases(j, hitters):
    """ESPN's baseball box has no columns for doubles, triples and steals. It names them in the notes under the box and in the plays."""
    def find(tid, last):
        last, _, first = last.strip().partition(", ")
        c = [h[3] for h in hitters if h[0] == tid and re.sub(r" (Jr\.?|Sr\.?|II|III)$", "", h[1]) == re.sub(r" (Jr\.?|Sr\.?|II|III)$", "", last) and h[2].startswith(first.rstrip("."))]
        return c[0] if len(c) == 1 else None

    for t in j["boxscore"].get("teams", []):
        for s in (x for d in t.get("details", []) for x in d.get("stats", [])):
            if s.get("name") in ("doubles", "triples"):
                for part in re.split(r"[;)]\s*", s.get("displayValue") or ""):
                    m = re.match(r"(.*?)(?: (\d+))?(?: ?\(|$)", part.strip().lstrip(","))
                    r = find(t["team"]["id"], m.group(1)) if m and m.group(1).strip() else None
                    if r:
                        n, triple = int(m.group(2) or 1), s["name"] == "triples"
                        r[9 + triple] += n
                        r[8] += n * (1 + triple)
    seen = set()  # the same steal is told twice, on the pitch and on the at-bat
    for p in j.get("plays", []):
        for last, base in re.findall(r"([A-Z][^,.;]*?) stole (second|third|home)", p.get("text") or ""):
            k = (last, base, json.dumps(p.get("period")))
            if k not in seen:
                seen.add(k)
                last = re.sub(r"^.*\band ", "", last)
                r = next((x for x in (find(q, last) for q in {h[0] for h in hitters}) if x), None)
                if r:
                    r[5] += 1


def nfl_positions(S):
    """NFL box scores carry no positions, so they come from the team rosters, once a week."""
    if S["posday"] and (NOW.date() - dt.date.fromisoformat(S["posday"])).days < 7:
        return
    ids = [t["team"]["id"] for t in espn("football/nfl/teams?limit=40")["sports"][0]["leagues"][0]["teams"]]
    with ThreadPoolExecutor(8) as ex:
        for j in ex.map(lambda i: espn(f"football/nfl/teams/{i}/roster"), ids):
            for g in j.get("athletes", []):
                for a in g["items"]:
                    p = a["position"]["abbreviation"]
                    S["pos"][a["id"]] = "RB" if p == "FB" else p
    S["posday"] = NOW.date().isoformat()


def rosters(L, hist, soon):
    """Every player's team today, from ESPN's team rosters, checked against the league's own site for hockey and baseball. A box score only
    knows the team a player was on that night, so trades and signings show up here first. Read every two hours when games are close."""
    old, S = hist.setdefault("rosters", {}).get(L), hist[L]
    if old and "ids" in old and (NOW - when(old["at"])).total_seconds() < (2 if soon else 24) * 3600 - 300:
        return old, False
    teams, on, names = [t["team"] for t in espn(f"{LEAGUE[L]}/teams?limit=40")["sports"][0]["leagues"][0]["teams"]], {}, collections.defaultdict(set)
    known = {team_key(n): t for t, n in S["teams"].items()}  # ESPN's team list and its box scores do not always use the same code (UTAH, UTA)
    for t in teams:
        t["abbreviation"] = known.get(team_key(t["displayName"]), t["abbreviation"])
    with ThreadPoolExecutor(8) as ex:
        for t, j in zip(teams, ex.map(lambda t: espn(f"{LEAGUE[L]}/teams/{t['id']}/roster"), teams)):
            for g in j.get("athletes", []):
                for a in g["items"] if "items" in g else [g]:
                    on[a["id"]] = t["abbreviation"]
                    names[t["abbreviation"]].add(clean(a.get("displayName") or a["fullName"]))
        if len(names) < .9 * len(teams):
            raise ValueError(f"only {len(names)} of {len(teams)} rosters came back")
        web = {}  # mlb.com's own number for each player, for their past seasons
        league, code = collections.defaultdict(set), {team_key(t["displayName"]): t["abbreviation"] for t in teams}
        try:
            if L == "NHL":
                abbr = {x["teamAbbrev"]["default"]: code.get(team_key(x["teamName"]["default"])) for x in get("https://api-web.nhle.com/v1/standings/now")["standings"]}
                for t, j in zip(abbr, ex.map(lambda t: get(f"https://api-web.nhle.com/v1/roster/{t}/current"), abbr)):
                    for p in j["forwards"] + j["defensemen"] + j["goalies"]:
                        league[clean(f"{p['firstName']['default']} {p['lastName']['default']}")].add(abbr[t])
            elif L == "MLB":
                ids = {x["id"]: code.get(team_key(x["name"])) for x in get("https://statsapi.mlb.com/api/v1/teams?sportId=1")["teams"]}
                for t, j in zip(ids, ex.map(lambda t: get(f"https://statsapi.mlb.com/api/v1/teams/{t}/roster?rosterType=40Man"), ids)):
                    for p in j.get("roster", []):
                        league[clean(p["person"]["fullName"])].add(ids[t])
                        web[clean(p["person"]["fullName"]) + "|" + str(ids[t])] = p["person"]["id"]
        except (OSError, ValueError, KeyError) as e:
            print("skipped the", L, "league site's rosters:", type(e).__name__)
    odd = []
    for pid, p in S["p"].items():  # where the two disagree, the league's own site is right
        n, i = clean(p["n"]), pid.lstrip("pkd")
        t = {x for x in league.get(n, ()) if x}
        if len(t) == 1 and on.get(i) not in t:
            if on.get(i):
                odd.append(f"{p['n']} {on[i]} to {min(t)}")
            on[i] = min(t)
            names[on[i]].add(n)
    hist["rosters"][L] = dict(at=stamp(), on=on, names={t: sorted(v) for t, v in names.items()}, odd=odd, both=bool(league), web=web, ids={t["id"]: t["abbreviation"] for t in teams})
    return hist["rosters"][L], True


def read_snaps(year):
    out = {}
    for x in csv.DictReader(io.StringIO(get(f"https://github.com/nflverse/nflverse-data/releases/download/snap_counts/snap_counts_{year}.csv", raw=True))):
        if x["position"] in ("QB", "RB", "FB", "HB", "WR", "TE") and x["game_type"] == "REG":
            d = x["pfr_game_id"][:8]
            out[f"{clean(x['player'])}|{d[:4]}-{d[4:6]}-{d[6:]}"] = float(x["offense_pct"] or 0)
    if not out:
        raise ValueError("empty file")
    return out


def snap_counts(hist):
    """Share of the offense's plays each NFL player was on the field for, by player and day, from the free nflverse files. Twice a day."""
    old = hist.get("snaps")
    if old and old["year"] == season_of("NFL") and (NOW - when(old["at"])).total_seconds() < 12 * 3600:
        return old
    year = season_of("NFL")
    out = read_snaps(year)
    hist["snaps"] = dict(at=stamp(), year=year, v=out)
    return hist["snaps"]


MEETINGS = 10                     # how many head-to-head games are kept
AGED = {0: 1, 1: .6, 2: .35}      # what a meeting counts for in the projection, by how many seasons ago it was
LOGS = "https://site.web.api.espn.com/apis/common/v3/sports/"


def mlb_log(who, year, code):
    """One baseball player's season from mlb.com, as rows like the ones add_game makes: {kind: [row]}, with the season on the end."""
    out = {"S": [], "G": []}
    j = get(f"https://statsapi.mlb.com/api/v1/people/{who}?hydrate=stats(group=%5Bhitting,pitching%5D,type=%5BgameLog%5D,season={year})")
    for part in j["people"][0].get("stats", []):
        for x in part["splits"]:
            v, opp = x["stat"], code.get(team_key(x["opponent"]["name"]))
            if x.get("gameType") != "R" or not opp:
                continue
            n = lambda *k: [num(v.get(q)) for q in k]
            head = [x["date"], int(not x["isHome"]), opp]
            if part["group"]["displayName"] == "hitting":
                if v.get("plateAppearances"):
                    out["S"].append(head + n("plateAppearances", "atBats", "hits", "runs", "homeRuns", "rbi", "stolenBases", "baseOnBalls", "strikeOuts", "totalBases", "doubles", "triples"))
            else:
                ip = str(v.get("inningsPitched") or "0").split(".")
                outs, st, er = 3 * num(ip[0]) + (num(ip[1]) if len(ip) > 1 else 0), int(num(v.get("gamesStarted")) > 0), num(v.get("earnedRuns"))
                out["G"].append(head + [round(outs / 3, 1), outs, num(v.get("hits")), er] + n("baseOnBalls", "strikeOuts", "wins", "losses", "saves") + [st, int(st and outs >= 18 and er <= 3)])
    return out


def past_meetings(hist, games, first=(), limit=240):
    """Games against the next opponent in the two seasons before this one (baseball: this one too, because its log here is short). ESPN's player
    logs say which games those were, for any team the player was on, and the box scores give every stat this page uses. Baseball comes from
    mlb.com. No credits. Each player and opponent is read once and kept until the game is over, so most runs ask for nothing."""
    H, t0 = hist.setdefault("h2h", {}), time.time()
    soon, todo, keep = {}, [], set()
    for g in sorted((g for g in games if g["state"] == "pre"), key=lambda g: g["start"]):
        for t, o in ((g["home"], g["away"]), (g["away"], g["home"])):
            soon.setdefault((g["sport"], t), (o, g["start"]))
    for L in LEAGUE:
        S, R = hist[L], hist.get("rosters", {}).get(L) or {}
        for i, p in S["p"].items():
            pid, t = i.lstrip("pkd"), R.get("on", {}).get(i.lstrip("pkd"), None if R else p["t"])
            if (L, t) in soon and p["s"][0] >= 3:
                tag = f"{L}|{pid}|{soon[L, t][0]}"
                if tag not in keep:
                    keep.add(tag)
                    if tag not in H or L == "MLB" and H[tag]["d"] != NOW.date().isoformat():  # a baseball series adds a meeting a day
                        todo.append((clean(p["n"]) not in first, soon[L, t][1], tag, L, pid, t, soon[L, t][0], p["n"]))
    for k in [k for k, v in H.items() if k not in keep and (NOW.date() - dt.date.fromisoformat(v["d"])).days > 2]:
        del H[k]
    todo.sort()
    boxes, bad, done, snaps = {}, 0, 0, {}

    def logs(x):
        _, _, _, L, pid, t, opp, name = x
        R, year = hist.get("rosters", {}).get(L) or {}, hist[L]["year"]
        try:
            if L == "MLB":
                who = (R.get("web") or {}).get(f"{clean(name)}|{t}")
                code = {team_key(n): c for c, n in hist[L]["teams"].items()}
                got = [(mlb_log(who, year - k, code), k) for k in (0, 1, 2)] if who else []
                return {q: [row + [k] for v, k in got for row in v[q] if row[2] == opp] for q in ("S", "G")}
            found = []
            for k in (1, 2):
                try:
                    j = get(f"{LOGS}{LEAGUE[L]}/athletes/{pid}/gamelog?season={year - k + (L in ('NBA', 'NHL'))}", tries=2)
                except urllib.error.HTTPError as e:
                    if e.code == 404:  # not in the league that year
                        continue
                    raise
                E = j.get("events") or {}
                for part in j.get("seasonTypes") or []:
                    if "Regular" in part.get("displayName", ""):
                        found += [(e["eventId"], k) for c in part["categories"] for e in c.get("events") or [] if e["eventId"] in E and (R.get("ids") or {}).get(E[e["eventId"]]["opponent"]["id"], E[e["eventId"]]["opponent"].get("abbreviation")) == opp]
            return sorted(set(found))
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            return None

    def box(x):
        L, i, k = x
        try:
            j, scratch = espn(f"{LEAGUE[L]}/summary?event={i}"), blank(L, 0)
            scratch["pos"] = hist[L].get("pos", {})
            add_game(L, scratch, j)
            return {q: v["g"][0] for q, v in scratch["p"].items()}
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            return None

    with ThreadPoolExecutor(10) as ex:
        for n in range(0, len(todo), 150):
            if time.time() - t0 > limit:
                break
            batch = todo[n:n + 150]
            got = list(ex.map(logs, batch))
            need = sorted({(x[3], i, k) for x, v in zip(batch, got) if isinstance(v, list) for i, k in v} - set(boxes))
            boxes.update(zip(need, ex.map(box, need)))
            for x, v in zip(batch, got):
                _, _, tag, L, pid, t, opp, name = x
                if v is None or isinstance(v, list) and any(boxes.get((L, i, k)) is None for i, k in v):
                    bad += 1  # not kept, so the next run asks again
                    continue
                if isinstance(v, list):
                    rows = collections.defaultdict(list)
                    for i, k in v:
                        if L == "NFL" and k not in snaps:
                            try:
                                snaps[k] = read_snaps(hist[L]["year"] - k)
                            except (OSError, ValueError, KeyError):
                                snaps[k] = {}
                        for pre in ("", "k", "d", "p"):
                            row = boxes[L, i, k].get(pre + pid)
                            if row:
                                kind = {"": "S", "k": "K", "d": "D", "p": "G"}[pre] if L != "NHL" else "S" if len(row) - 4 == len(COL[L]["S"]) else "G"
                                rows[kind].append([*row[:2], opp, *row[3:], k])
                    v = rows
                out = {}
                for kind, rows in v.items():
                    pos = max(hist[L]["p"].get({"K": "k", "D": "d"}.get(kind, "") + pid, {}).get("c", {"": 1}).items(), key=lambda q: q[1])[0]
                    out[kind] = [row + [int(partial(L, kind, pos, row[:-1], snaps.get(row[-1], {}).get(f"{clean(name)}|{row[0]}")))] for row in sorted(rows, key=lambda q: q[0], reverse=True)]
                H[tag] = {"d": NOW.date().isoformat(), **{k: v for k, v in out.items() if v}}
                done += 1
    return done, len(todo) - done, bad, len(boxes)


def season(L, hist):
    """Add every finished regular-season game that is not in the cache yet."""
    year = season_of(L)
    S = hist.get(L)
    if not S or S["year"] != year or S.get("v") != CACHE:
        S = hist[L] = blank(L, year)
    if L == "NFL":
        nfl_positions(S)
    (m1, d1), (m2, d2) = SEASON[L]
    a, b = dt.date(year, m1, d1), min(dt.date(year + (m2 < m1), m2, d2), NOW.date())
    if S["last"]:
        a = max(a, dt.date.fromisoformat(S["last"]) - dt.timedelta(3))
    if a > b:
        return S, 0, 0
    days = [(a + dt.timedelta(i)).strftime("%Y%m%d") for i in range((b - a).days + 1)]
    have = set(S["ids"])

    def finished(x):
        return [(e["date"], e["id"]) for e in espn(f"{LEAGUE[L]}/scoreboard?dates={x}&limit=100").get("events", []) if e["status"]["type"]["completed"] and e["season"]["type"] == 2 and e["id"] not in have]

    def box(i):
        try:
            return espn(f"{LEAGUE[L]}/summary?event={i}")
        except (OSError, ValueError):
            return None

    new = bad = 0
    with ThreadPoolExecutor(10) as ex:
        ids = sorted({g for l in ex.map(finished, days) for g in l})
        for k in range(0, len(ids), 60):  # in batches, so the box scores never pile up in memory
            for (date, i), j in zip(ids[k:k + 60], ex.map(box, [i for _, i in ids[k:k + 60]])):
                try:
                    if j is None:
                        bad += 1
                        continue  # not marked as read, so the next run tries it again
                    if add_game(L, S, j):
                        new += 1
                    S["ids"].append(i)
                except (KeyError, TypeError, ValueError, IndexError) as e:
                    bad += 1
                    S["ids"].append(i)
                    print("skipped", L, "game", i, repr(e))
    if not bad:
        S["last"] = b.isoformat()
    return S, new, bad


def mlb_totals(S):
    """ESPN's box has no steals or total bases by player. MLB's own season totals fill those in, once a day."""
    if S.get("totday") == NOW.date().isoformat():
        return
    j = get(f"https://statsapi.mlb.com/api/v1/stats?stats=season&group=hitting&season={S['year']}&sportId=1&limit=2000&playerPool=ALL")
    S["tot"] = {clean(x["player"]["fullName"]) + "|" + clean(x["team"]["name"]): [x["stat"]["stolenBases"], x["stat"]["totalBases"], x["stat"]["gamesPlayed"]] for x in j["stats"][0]["splits"] if x.get("team")}
    S["totday"] = NOW.date().isoformat()


def shot_propz(hist):
    """Shot Propz's free tables: what each NHL team allows to each position. Read once a day, with credit on the site."""
    old = hist.get("shotpropz")
    if old and old["day"] == NOW.date().isoformat():
        return old
    cell = lambda c: html.unescape(re.sub(r"\s+", " ", re.sub("<[^>]+>", " ", c))).strip()
    fix, out, upd = {"SJS": "SJ", "TBL": "TB", "LAK": "LA", "NJD": "NJ"}, {}, None
    for k, page in {"sog": "sog", "g": "goals", "a": "assists", "pts": "points", "ppp": "pp-points"}.items():
        s = get(f"https://shotpropz.com/nhl/{page}-against-by-position/", raw=True)
        time.sleep(1)
        upd = re.search(r"Last updated: ([A-Z][a-z]+ \d+, \d{4})", cell(s)).group(1)
        T = [[[cell(c) for c in re.findall(r"<t[hd].*?</t[hd]>", r, re.S)] for r in re.findall(r"<tr.*?</tr>", t, re.S)] for t in re.findall(r"<table.*?</table>", s, re.S)]
        full = [t for t in T if t and t[0][:3] == ["Rk", "Team", "GP"] and len(t) >= 31]
        if len(full) != 4:
            raise ValueError("the page layout changed")
        for t, pos in zip(full, ("C", "LW", "RW", "D")):
            for r in t[1:]:
                a = r[1].split()[0]
                out.setdefault(k, {}).setdefault(fix.get(a, a), {})[pos] = [float(r[3]), int(r[0])]
    hist["shotpropz"] = {"day": NOW.date().isoformat(), "at": upd, "t": out}
    return hist["shotpropz"]


# ---------------------------------------------------------------- live feeds
def american(o, *path):
    for k in path:
        o = (o or {}).get(k) if isinstance(o, dict) else None
    x = str(o or "").strip().lower().lstrip("ou+")
    try:
        return 100.0 if x == "even" else float(x)
    except ValueError:
        return None


def schedule(L):
    """Games from ESPN: live scores, starters, and the DraftKings line ESPN shows."""
    first = (NOW - dt.timedelta(hours=12)).date()
    days = [(first + dt.timedelta(i)).strftime("%Y%m%d") for i in range(AHEAD[L] + 1)]
    out = {}
    for x in days:
        for e in espn(f"{LEAGUE[L]}/scoreboard?dates={x}&limit=100").get("events", []):
            c = e["competitions"][0]
            t = {q["homeAway"]: q for q in c["competitors"]}
            if len(t) != 2 or e["season"]["type"] not in (2, 3):
                continue
            o = next(iter(c.get("odds") or []), None) or {}
            g = dict(id=e["id"], sport=L, start=e["date"], state=e["status"]["type"]["state"], detail=e["status"]["type"].get("shortDetail"),
                     home=t["home"]["team"]["abbreviation"], away=t["away"]["team"]["abbreviation"], homeName=t["home"]["team"]["displayName"], awayName=t["away"]["team"]["displayName"],
                     score=[num(t["home"].get("score")), num(t["away"].get("score"))], book=(o.get("provider") or {}).get("displayName") or (o.get("provider") or {}).get("name"))
            g["odds"] = dict(ml=[american(o, "moneyline", s, "close", "odds") for s in ("home", "away")], spread=american(o, "pointSpread", "home", "close", "line"),
                             spreadOdds=[american(o, "pointSpread", s, "close", "odds") for s in ("home", "away")], total=american(o, "total", "over", "close", "line"),
                             totalOdds=[american(o, "total", s, "close", "odds") for s in ("over", "under")],
                             open=dict(ml=[american(o, "moneyline", s, "open", "odds") for s in ("home", "away")], spread=american(o, "pointSpread", "home", "open", "line"), total=american(o, "total", "over", "open", "line"))) if o else None
            for s in ("home", "away"):
                p = next(iter(t[s].get("probables") or []), None)
                if p and p.get("athlete"):
                    g[s + "Starter"] = [p["athlete"]["displayName"], (p.get("status") or {}).get("name") or "Expected"]
            out[e["id"]] = g
    return list(out.values())


def nhl_scores(games):
    """NHL's own scoreboard is quicker than ESPN's during games."""
    j = get("https://api-web.nhle.com/v1/score/now")
    fix, n = {"SJS": "SJ", "TBL": "TB", "LAK": "LA", "NJD": "NJ"}, 0
    for x in j.get("games", []):
        h, a = (fix.get(x[k]["abbrev"], x[k]["abbrev"]) for k in ("homeTeam", "awayTeam"))
        g = next((g for g in games if g["sport"] == "NHL" and (g["home"], g["away"]) == (h, a) and us_day(g["start"]) == us_day(x["startTimeUTC"])), None)
        if g and x["gameState"] in ("LIVE", "CRIT", "OFF", "FINAL"):
            g["score"], n = [x["homeTeam"].get("score", 0), x["awayTeam"].get("score", 0)], n + 1
            live = x["gameState"] in ("LIVE", "CRIT")
            g["state"] = "in" if live else "post"
            if live:
                g["detail"] = f"P{x.get('period', '')} {(x.get('clock') or {}).get('timeRemaining', '')}".strip()
    return len(j.get("games", [])), n


def mlb_schedule():
    """MLB's own schedule: next games and probable pitchers. Empty in the off-season."""
    a = NOW.date()
    j = get(f"https://statsapi.mlb.com/api/v1/schedule?sportId=1&startDate={a}&endDate={a + dt.timedelta(100)}&gameType=R&hydrate=probablePitcher")
    out = [dict(start=g["gameDate"], home=g["teams"]["home"]["team"]["name"], away=g["teams"]["away"]["team"]["name"],
                hp=(g["teams"]["home"].get("probablePitcher") or {}).get("fullName"), ap=(g["teams"]["away"].get("probablePitcher") or {}).get("fullName")) for d in j.get("dates", []) for g in d["games"]]
    return out


def injuries(L):
    out = {}
    for t in espn(f"{LEAGUE[L]}/injuries").get("injuries", []):
        for i in t.get("injuries", []):
            if i.get("status") != "Active":
                out[clean(i["athlete"]["displayName"])] = [i.get("status"), (i.get("details") or {}).get("type"), i.get("date"), t.get("displayName")]
    return out


# ESPN's words for a player who will not play (Injured Reserve, 10-Day-IL, Suspension and so on) and for one who might not. The page has the same two.
IS_OUT = re.compile(r"\bout\b|doubtful|injured reserve|\bir\b|\bil\b|injured list|suspen|bereavement|paternity|physically unable|non-football", re.I)
IS_GTD = re.compile(r"questionable|day-to-day|game.time|\bgtd\b", re.I)


def health(inj, p, teams):
    """"out", "gtd" or None. The team has to match too, so a namesake's injury is not his."""
    i = inj.get(clean(p["n"]))
    if not i or i[3] and i[3] != teams.get(p["t"]):
        return None
    return "out" if IS_OUT.search(i[0] or "") else "gtd" if IS_GTD.search(i[0] or "") else None


def kalshi(games):
    """Yes bid and ask, in cents, for every open player prop and game winner."""
    props, wins = [], []
    active = {g["sport"] for g in games if g["state"] != "post"}
    todo = [(L, "@" + kind, s[:-4] + end, "") for L, s in GAME_SERIES.items() if L in active for kind, end in GAME_KINDS.items()] + [(L, k, m[4], "") for L in MARKETS if L in active for k, m in MARKETS[L].items() if m[4]]
    limit = {L: (NOW + dt.timedelta(AHEAD[L] + 1)).timestamp() for L in LEAGUE}
    asked, end = len(todo), time.time() + 180
    # Kalshi limits requests by address, and GitHub's addresses are shared. So this asks about once a second,
    # and a request that is turned away goes to the back of the line instead of being repeated at once.
    while todo and time.time() < end:
        L, key, series, cur = todo.pop(0)
        time.sleep(1)
        try:
            j = get(f"https://external-api.kalshi.com/trade-api/v2/markets?series_ticker={series}&status=open&limit=1000&cursor={cur}", tries=1)
        except (OSError, ValueError):
            todo.append((L, key, series, cur))
            continue
        for m in j.get("markets", []):
            try:
                bid, ask = float(m.get("yes_bid_dollars") or 0), float(m.get("yes_ask_dollars") or 0)
                if not 0 < bid < ask < 1 or when(m["occurrence_datetime"]).timestamp() > limit[L]:
                    continue  # with nobody offering one of the sides there is no fair price to read
                row = dict(sport=L, bid=round(bid * 100, 1), ask=round(ask * 100, 1), ev=m["event_ticker"].split("-", 1)[1])
                if key[0] == "@":
                    code = m["ticker"].rsplit("-", 1)[1]
                    wins.append(dict(row, kind=key[1:], team=code if key == "@ml" else re.sub(r"\d+$", "", code), line=m.get("floor_strike")))
                elif m.get("strike_type") == "greater":
                    props.append(dict(row, stat=key, player=m["yes_sub_title"].rsplit(":", 1)[0], line=m["floor_strike"]))
            except (KeyError, TypeError, ValueError):
                continue
        if j.get("cursor"):
            todo.insert(0, (L, key, series, j["cursor"]))
    return props, wins, {(L, key): series for L, key, series, _ in todo}, asked


# ---------------------------------------------------------------- the two paid feeds
class ApiError(Exception):
    pass


def paid(api, path, hist, **q):
    """One call to a paid feed. Notes the credits it says are left, and never lets the key into an error."""
    url, head = f"https://api.the-odds-api.com/v4/sports{path}", dict(AGENT)
    if api == "odds":
        q["apiKey"] = KEYS[api]
    else:
        url, head["X-API-Key"] = f"https://parlay-api.com/v1/sports{path}", KEYS[api]
    head_in = {}
    try:
        with urllib.request.urlopen(urllib.request.Request(url + ("?" + urllib.parse.urlencode(q) if q else ""), headers=head), timeout=40) as r:
            head_in, body = r.headers, json.loads(r.read())
    except urllib.error.HTTPError as e:
        head_in = e.headers or {}
        why = {401: "the key was refused, check the GitHub Secret", 402: "out of credits", 403: "out of credits, or the key was refused", 422: "it did not accept the request", 429: "too many requests"}.get(e.code, f"error {e.code}")
        raise ApiError(why) from None
    except (OSError, ValueError) as e:
        raise ApiError(type(e).__name__) from None
    finally:
        try:
            left, C = head_in.get("x-requests-remaining"), hist["credits"][api]
            if left is not None:
                left = int(float(left))
                if C.get("left") is not None and left < C["left"]:
                    C["spent"] = C.get("spent", 0) + C["left"] - left
                C.update(left=left, at=stamp())
        except ValueError:
            pass
    return body


def budget(api, hist):
    """Today's share of what is left this month. Both allowances are treated as starting again on the 1st."""
    day = (NOW - dt.timedelta(hours=10)).date()  # a night's slate counts as one day
    C = hist["credits"][api]
    paid(api, "", hist)  # the list of sports is free, and its answer says how many credits are left
    if C.get("day") != day.isoformat() and C.get("left") is not None:
        nxt = (NOW.date().replace(day=1) + dt.timedelta(32)).replace(day=1)
        C.update(day=day.isoformat(), spent=0, allow=max(0, C["left"] - RESERVE[api]) // max(1, (nxt - NOW.date()).days))
    return max(0, min(C.get("allow", 0) - C.get("spent", 0), (C.get("left") or 0) - RESERVE[api]))


def team_key(n):
    n = unicodedata.normalize("NFKD", n or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"^la ", "los angeles ", re.sub(r"[^a-z0-9 ]", "", n)).strip()


def find_game(games, L, home, away, start=None):
    h, a = team_key(home), team_key(away)
    for g in games:
        if g["sport"] == L and (not start or abs((when(g["start"]) - when(start)).total_seconds()) < 21600):
            H, A = team_key(g["homeName"]), team_key(g["awayName"])
            if (H == h or H.split()[-1] == h.split()[-1]) and (A == a or A.split()[-1] == a.split()[-1]) if h and a else False:
                return g
    return None


def tonight(games):
    """Games that have not started on the current US slate, which runs until 10:00 UTC. A sport with none costs nothing. When the last of them
    has started, Run workflow moves on to the next day that has games."""
    end = (NOW - dt.timedelta(hours=10)).replace(hour=0, minute=0, second=0, microsecond=0) + dt.timedelta(hours=34)
    ahead = sorted((g for g in games if g["state"] == "pre" and when(g["start"]) > NOW), key=lambda g: when(g["start"]))
    if FORCE and ahead:
        while when(ahead[0]["start"]) >= end:
            end += dt.timedelta(days=1)
    return [g for g in ahead if when(g["start"]) < end]


def two_way(rows, over, under):
    o, u = rows.get(over), rows.get(under)
    return [o, u] if o and u else None


def pull_parlay(hist, slate, left):
    """PrizePicks and FanDuel props (3 credits a sport) and the biggest game line moves of the last 24 hours (2 credits)."""
    store, sports = hist["odds"]["parlay"], [L for L in LEAGUE if any(g["sport"] == L for g in slate)]
    done, trouble = [], []
    for L in sports:
        if left < 5:
            trouble.append(f"{L} skipped to save credits")
            continue
        left -= 5
        try:
            rows = paid("parlay", f"/{APISPORT[L]}/props", hist, bookmakers="prizepicks,fanduel", oddsFormat="american", limit=10000)
            rows = rows if isinstance(rows, list) else rows.get("data") or rows.get("props") or []
            out = []
            for x in rows:
                name, who, book = str(x.get("market_key") or ""), x.get("player"), x.get("bookmaker")
                if not name or x.get("line") is None or not who:
                    continue
                g = find_game(slate, L, x.get("home_team"), x.get("away_team"), x.get("commence_time"))
                tag = {"standard": "S", "goblin": "G", "demon": "D"}.get(str(x.get("odds_type") or "standard").lower())
                if not g or book == "prizepicks" and not tag:
                    continue  # promotions, with a line that is only there to be given away
                part = x.get("period") not in (None, "FULL", "UNKNOWN", "full")  # a quarter, half or period
                both = " + " in who or "combo" in name.lower()  # two players added together
                key = None if part else stat_of(L, re.sub(r"_?\(?combo\)?", "", name, flags=re.I) if both else name)
                o, u = x.get("over_price"), x.get("under_price")
                if book == "prizepicks":
                    only = {"over": "O", "more": "O", "under": "U", "less": "U"}
                    sides = {only.get(str(q).lower()) for q in x.get("allowed_sides") or []} - {None}
                    side = sides.pop() if len(sides) == 1 else "O" if x.get("under_available") is False else None
                    if key and not both:
                        out.append(["P", who, key, float(x["line"]), g["id"], side, tag])
                    elif tag == "S":  # still shown on the website, with a rating when it is two players we have games for
                        label = re.sub(r"^player_", "", name).replace("_", " ") + (f", {x['period']}" if part and str(x["period"]).lower() not in name.lower() else "")
                        out.append(["X", who, label[:1].upper() + label[1:], float(x["line"]), g["id"], side, key if both else None])
                elif book == "fanduel" and o and key and not both:
                    out.append(["F", who, key, float(x["line"]), g["id"], o, u or None])
            store.setdefault(L, {}).update(at=stamp(), rows=out)
            kinds = collections.Counter(r[6] for r in out if r[0] == "P")
            done.append(f"{L} {sum(r[0] in 'PX' for r in out)} PrizePicks lines of {len({r[2] for r in out if r[0] in 'PX'})} kinds, {kinds['G']} goblins and {kinds['D']} demons")
        except (ApiError, KeyError, TypeError, ValueError, AttributeError) as e:
            trouble.append(f"{L} props: {e}")
            if "refused" in str(e) or "credits" in str(e):
                break
        try:
            j = paid("parlay", f"/{APISPORT[L]}/line-movement", hist, since="24h", market="h2h,spreads,totals")
            moves = []
            for m in j.get("movements") or []:
                g = find_game(slate, L, m.get("home_team"), m.get("away_team"), m.get("commence_time"))
                if g:
                    home = team_key(m.get("team") or m["home_team"]) == team_key(m["home_team"])
                    moves.append(dict(game=g["id"], market=m["market"], home=home, a=m.get("from"), b=m.get("to"), pa=m.get("from_probability_pct"), pb=m.get("to_probability_pct"), books=m.get("books"), moved=m.get("books_moved")))
            store.setdefault(L, {}).update(moved_at=stamp(), moves=moves)
            done.append(f"{len(moves)} line moves")
        except (ApiError, KeyError, TypeError, ValueError, AttributeError) as e:
            trouble.append(f"{L} line movement: {e}")
    return done, trouble


def pull_odds(hist, slate, left, props_only, props_cap):
    """Pinnacle, FanDuel and PrizePicks. Up to ten named books cost the same as one region, so naming these three is half
    the price of regions=us,us_dfs and brings the same lines. Game lines cost 3 credits a sport. Props cost 1 for each prop of each game, so they go
    where they can settle the most PrizePicks lines, in games that start within the next three hours."""
    store, done, trouble = hist["odds"], [], []
    sports = [L for L in LEAGUE if any(g["sport"] == L for g in slate)]
    prices = lambda b, L: {m["key"]: m["outcomes"] for m in b.get("markets", [])}
    if not props_only:
        for L in sports:
            if left < 3:
                trouble.append(f"{L} game lines skipped to save credits")
                continue
            try:
                got = {}
                for e in paid("odds", f"/{APISPORT[L]}/odds", hist, bookmakers="pinnacle,fanduel", markets="h2h,spreads,totals", oddsFormat="american"):
                    g = find_game(slate, L, e["home_team"], e["away_team"], e["commence_time"])
                    for b in e.get("bookmakers", []) if g else []:
                        m, row = prices(b, L), {}
                        side = lambda k, f: {("home" if o["name"] == e["home_team"] else "away" if o["name"] == e["away_team"] else o["name"].lower()): o.get(f) for o in m.get(k, [])}
                        p = side("h2h", "price")
                        row["ml"] = [p.get("home"), p.get("away")]
                        row["spread"], p = side("spreads", "point").get("home"), side("spreads", "price")
                        row["spreadOdds"] = [p.get("home"), p.get("away")]
                        row["total"], p = side("totals", "point").get("over"), side("totals", "price")
                        row["totalOdds"] = [p.get("over"), p.get("under")]
                        got.setdefault(g["id"], {})[b["key"]] = row
                left -= 3
                store["main"][L] = {"at": stamp(), "games": got}
                done.append(f"{L} game lines")
            except (ApiError, KeyError, TypeError, ValueError) as e:
                trouble.append(f"{L} game lines: {e}")
                if "refused" in str(e) or "credits" in str(e):
                    return done, trouble
    # Which game and prop to ask about next
    soon = [g for g in slate if (when(g["start"]) - NOW).total_seconds() < 10800]
    if FORCE:
        soon = slate
    fresh = lambda g: g["id"] in store["props"] and not FORCE and (NOW - when(store["props"][g["id"]]["at"])).total_seconds() < 3 * 3600  # prices past BOOK_AGE are not used, so they are bought again
    want = []
    for g in soon:
        if fresh(g):
            continue
        L = g["sport"]
        rows = [r for r in store["parlay"].get(L, {}).get("rows", []) if r[4] == g["id"] or r[0] == "P"]
        have = {r[2] for r in rows if r[0] == "P"}
        rows = [r for r in rows if r[4] == g["id"]]
        fd, fdl = {(clean(r[1]), r[2]) for r in rows if r[0] == "F"}, {(clean(r[1]), r[2], r[3]) for r in rows if r[0] == "F"}
        n, m = collections.Counter(), collections.Counter()  # how many PrizePicks lines each prop, and its other lines, would settle
        for r in rows:
            if r[0] != "P":
                continue
            who, k = clean(r[1]), r[2]
            if (r[6] if len(r) > 6 else "S") == "S":
                n[k] += k not in NO_PINNACLE.get(L, ()) or (who, k) not in fd
                m[k] += k in ALT_ONLY.get(L, ()) and (who, k) not in fd
            else:
                m[k] += (who, k, r[3]) not in fdl
        for i, (k, name) in enumerate(APIPROP[L].items()):
            if k in OWN[L]:
                if k in NICHE[L] and k not in have:
                    want.append((99, -i, g["id"], name))
                continue
            if n[k] or not rows and i < 2:
                want.append((n[k], -i, g["id"], name))
            if m[k] and k in ALTERNATE[L]:
                want.append((m[k] * .8, -i, g["id"], name + "_alternate"))
    left = min(left, props_cap)
    picks = collections.defaultdict(list)
    for _, _, i, name in sorted(want, reverse=True)[:max(0, left)]:
        picks[i].append(name)
    ids, lines = {}, 0
    for L in {g["sport"] for g in soon if g["id"] in picks}:
        try:  # the list of games is free
            for e in paid("odds", f"/{APISPORT[L]}/events", hist):
                g = find_game(slate, L, e["home_team"], e["away_team"], e["commence_time"])
                if g:
                    ids[g["id"]] = (L, e["id"])
        except (ApiError, KeyError, TypeError) as e:
            trouble.append(f"{L} games: {e}")
    for i, names in picks.items():
        if i not in ids:
            continue
        L, eid = ids[i]
        try:
            back = CODES[L]
            got = collections.defaultdict(dict)
            for b in paid("odds", f"/{APISPORT[L]}/events/{eid}/odds", hist, bookmakers="pinnacle,fanduel,prizepicks", markets=",".join(names), oddsFormat="american").get("bookmakers", []):
                for m in b["markets"]:
                    k, other = back.get(m["key"].replace("_alternate", "")), m["key"].endswith("_alternate")
                    for o in m["outcomes"] if k else ():
                        if o.get("point") is not None and o.get("description"):
                            p = got[b["key"], o["description"], k, float(o["point"])]
                            p[o["name"]] = o["price"]
                            p["other"] = p.get("other", True) and other
            rows = [["N" if b == "pinnacle" else "F", who, k, line, i, p["Over"], p.get("Under")] for (b, who, k, line), p in got.items() if b != "prizepicks" and p.get("Over")]
            # "A" is one of PrizePicks' other lines: a goblin or a demon, told apart later by where the standard line is
            rows += [["P", who, k, line, i, "O" if "Under" not in p else "U" if "Over" not in p else None, "A" if p["other"] else "S"] for (b, who, k, line), p in got.items() if b == "prizepicks"]
            store["props"][i] = {"at": stamp(), "sport": L, "rows": rows}
            lines += len(rows)
            time.sleep(.3)
        except (ApiError, KeyError, TypeError, ValueError) as e:
            trouble.append(f"{L} props: {e}")
            if "refused" in str(e) or "credits" in str(e):
                break
    if picks:
        done.append(f"{lines} Pinnacle, FanDuel and PrizePicks props from {len(picks)} games")
    return done, trouble


def paid_feeds(hist, games):
    """Decides whether this run may spend credits, then reads what fits."""
    hist.setdefault("credits", {})
    hist.setdefault("odds", {"parlay": {}, "main": {}, "props": {}})
    for a in KEYS:
        hist["credits"].setdefault(a, {})
    known = {g["id"] for g in games}
    hist["odds"]["props"] = {i: x for i, x in hist["odds"]["props"].items() if i in known}
    slate, peak = tonight(games), PEAK(NOW.hour)
    start = NOW.replace(hour=20, minute=0, second=0, microsecond=0) - dt.timedelta(days=NOW.hour < 20)
    label = {"odds": "The Odds API", "parlay": "ParlayAPI"}
    for api in ("parlay", "odds"):  # PrizePicks first: its lines decide which Pinnacle prices are worth buying
        C, name = hist["credits"][api], label[api]
        if not KEYS[api]:
            note(name, False, f"no key. Add the {api.upper()}_API_KEY secret on GitHub")
            continue
        left = lambda: "" if C.get("left") is None else f" {C['left']} credits left."
        if not FORCE and not peak:
            note(name, True, f"resting until 20:00 UTC, showing the last prices.{left()}")
            continue
        if not slate:
            note(name, True, f"no games to price on this slate, nothing spent.{left()}")
            continue
        try:
            try:
                room = budget(api, hist)
            except ApiError as e:
                if not FORCE or "refused" in str(e):
                    raise
                room = 0
            if FORCE:  # Run workflow always asks, also when the service did not say how many credits are left
                room = C["left"] if C.get("left") is not None else 100
            sports = len({g["sport"] for g in slate})
            if api == "parlay":
                each = 5 * sports
                times = max(1, (C.get("allow", 0)) // each)  # how many full pulls today's share pays for, spread over the peak hours
                gap = max(900, PEAK_HOURS * 3600 / times)
                due = FORCE or not C.get("pull") or (NOW - when(C["pull"])).total_seconds() > gap - 300 or when(C["pull"]) < start
                if not due or room < 5:
                    note(name, True, f"saving credits, next pull {'later tonight' if room >= 5 else 'on the next slate'}.{left()}")
                    continue
                done, bad = pull_parlay(hist, slate, room)
                C["pull"] = stamp()
            else:
                had = C.get("main_day") == C.get("day") and not FORCE
                # While some games are hours away, keep their share of today's credits for them
                soon = sum((when(g["start"]) - NOW).total_seconds() < 10800 for g in slate)
                after = room - (0 if had else 3 * sports)
                cap = MANUAL_PROPS if FORCE else math.ceil(max(0, after) * soon / len(slate))
                done, bad = pull_odds(hist, slate, room, had, cap)
                if not bad or done:
                    C["main_day"] = C.get("day")
            note(name, not bad, "; ".join(done + bad or ["nothing new to buy, saving credits"]) + f".{left()}")
        except Exception as e:
            note(name, False, f"{e if isinstance(e, ApiError) else type(e).__name__}. Showing the last prices.{left()}")


# ---------------------------------------------------------------- projections and matching
# hl: games until a game counts half. k: games of the position average mixed in. s: how much of the opponent's record to believe.
# Settings were fitted on past games of the 2026-27 season. NFL matchups did not improve projections, so s is 0 there.
SET = {"NFL": (8, 2, 0), "NBA": (10, 2, .25), "NHL": (45, 4, .5), "MLB": (60, 4, .5)}
MIN = {"NFL": (3, 1.5), "NBA": (5, 10), "NHL": (5, 12.5), "MLB": (40, 3)}  # games and average usage for a player to be listed
# Default fantasy points per stat: PPR, ESPN points (NBA, MLB) and Yahoo points (NHL). The website can switch formats.
FANTASY = {
    "NFL": {"S": [.04, 4, -2, .1, 6, 1, .1, 6, -2, 0, 0, 0, 0], "K": [3, 1], "D": [1, 0, 2]}, "NBA": {"S": [1, 1, 2, -1, 1, -1, 1, 2, 4, 4, -2]},
    "NHL": {"S": [6, 4, 2, .9, 0, 1, 2], "G": [5, -3, .6, 5]}, "MLB": {"S": [0, 0, 1, 0, 1, 1, 1, -1, 1], "G": [1, -1, -2, -1, 1, 5, -2, 5, 0]},
}
# How many at each position are safe starters in a 12-team league
STARTERS = {"NFL": {"QB": 8, "RB": 14, "WR": 18, "TE": 6}, "NBA": {"*": 60}, "NHL": {"C": 24, "W": 24, "D": 16, "G": 8}, "MLB": {"C": 6, "1B": 8, "2B": 8, "3B": 8, "SS": 8, "OF": 20, "DH": 5, "SP": 20, "RP": 8}}
group = lambda L, pos: "*" if L == "NBA" else "W" if L == "NHL" and pos in ("LW", "RW") else pos
dot = lambda w, v: sum(a * b for a, b in zip(w, v))


def build_players(L, S, wanted=(), snaps=None):
    """Everyone who plays regularly, with a season average and a recent-weighted line that starts from the position average."""
    out = []
    for pid, p in S["p"].items():
        s, n = p["s"], p["s"][0]
        G = p["g"][::-1]
        real = {k: v for k, v in p["c"].items() if k not in ("PH", "PR")} or p["c"]
        pos = max(real, key=real.get)
        need, use = MIN[L]
        if pos == "G" and L == "NHL":
            use = 0
        if L == "MLB" and p["k"] == "G":
            need, use = 15, .8
        if p["k"] in "KD":
            need, use = 3, 0 if p["k"] == "K" else 2.5
        # Partial games. A player who is mostly on for short spells is simply used that way, so nothing is left out for them
        cut = [i for i, x in enumerate(G) if partial(L, p["k"], pos, x, (snaps or {}).get(f"{clean(p['n'])}|{x[0]}"))]
        off = [len(cut)] + [sum(c) for c in zip(*(G[i][3:] for i in cut))] if L == "NFL" and cut else (p.get("x") if L != "NFL" else None) or [0] * len(s)
        short = off[0] * 2 > n or n - off[0] < 3 or L == "NFL" and sum(i < 4 for i in cut) >= 2  # two of the last four: that is his role now
        if short:
            cut, off = [], [0] * len(s)
        full, s = n - off[0], [a - b for a, b in zip(s, off)]
        few = n < need or p["s"][1] / n < use
        if pos in ("PH", "PR") or few and (n < 3 or clean(p["n"]) not in wanted):
            continue
        avg = [x / full for x in s[2:]]
        if L == "MLB" and p["k"] == "S":
            x = (S.get("tot") or {}).get(clean(p["n"]) + "|" + clean(S["teams"].get(p["t"])))
            if x and x[2]:
                avg[5], avg[8] = x[0] / x[2], x[1] / x[2]
        out.append(dict(id=pid.lstrip("pkd"), n=p["n"], t=p["t"], p=pos, k=p["k"], c=n, short=short, full=full, u=round(s[1] / full, 1), a=avg, g=G, cut=[i for i in cut if i < 20], cut_all=set(cut), kept=[x for i, x in enumerate(G) if i not in set(cut)], **({"few": 1} if few else {})))  # few: listed only because someone prices a prop on them
    by = collections.defaultdict(list)
    for p in out:
        if "few" not in p:
            by[p["p"]].append(p["a"])
    mean = {k: [sum(c) / len(v) for c in zip(*v)] for k, v in by.items()}
    out = [p for p in out if p["p"] in mean]
    hl, k0, _ = SET[L]
    for p in out:
        if L == "MLB":  # season average, because the season's last games say little about the next season's first
            w, line = k0 + p["full"], [m * k0 + a * p["full"] for m, a in zip(mean[p["p"]], p["a"])]
        else:
            w, line = k0, [m * k0 for m in mean[p["p"]]]
            for i, row in enumerate(p["kept"]):
                q = .5 ** (i / hl)
                w += q
                for j, x in enumerate(row[4:]):
                    line[j] += q * x
        p["l"] = [round(x / w, 3) for x in line]
        if L == "NHL" and p["k"] == "S":  # a coach changes ice time quickly, so its average leans on the last few games
            j, w = COL[L]["S"].index("toi"), [.5 ** (i / 6) for i in range(len(p["kept"]))]
            p["l"][j] = round(sum(q * r[4 + j] for q, r in zip(w, p["kept"])) / sum(w), 3)
        p["a"] = [round(x, 3) for x in p["a"]]
        p["f"] = [x for i, x in enumerate(p["g"][:20]) if i not in p["cut"]]  # the last 20 games without the partial ones
    return out


# The multi-factor projection. Each part is its own estimate of the player's next game, and the weights add up to 1.
FACTOR = {"base": .45, "def": .25, "env": .15, "split": .15}
WINDOW = {"season": .4, "l10": .4, "l5": .2}   # what the player baseline is made of
DAMPEN = .5                                    # how much of the opponent's difference from average is believed
STEADY = 3
SCORING = {"NBA": {"pts", "fg3", "fgm", "ast", "ftm"}, "NHL": {"sog", "g", "a", "ppp"}}
STILL = {"toi", "pptoi", "pm", "fow", "pf"}     # numbers an opponent hardly changes
PARK = {"h": .5, "dbl": .5, "tpl": .5, "tb": .7, "hr": 1, "r": 1, "rbi": 1, "er": 1}
within = lambda x, a, b: max(a, min(b, x))


def surroundings(L, S, P, al, mean, sp=None):
    """Team numbers the projection needs, per game: what each team allows, its pace, its defensive rating and its building."""
    c = COL[L]["S"]
    at = {n: i for i, n in enumerate(c)}
    allow = {t: [sum(v[i] for q, v in a.items() if len(v) == len(c) and (q not in ("G", "SP") or L == "NBA")) for i in range(len(c))] for t, a in al.items()}
    made = {t: [x / S["n"][t] for x in S.get("made", {}).get(t, {}).get("S", [0] * len(c))] for t in al}
    mid = lambda d: sum(d.values()) / len(d) if d else 0
    E = {"al": al, "mean": mean, "allow": allow, "lg": [mid({t: v[i] for t, v in allow.items()}) for i in range(len(c))], "pace": {}, "rating": {}, "pen": {}, "park": {}, "score": {}, "sp": {}}
    by = collections.defaultdict(list)
    for p in P:
        if "few" not in p:
            by[p["p"]].append(p["a"])
    E["usual"] = {pos: [sum(x) / len(v) for x in zip(*v)] for pos, v in by.items()}  # the average player at each position
    for t in al:
        if L == "NBA":
            poss = lambda v: v[at["fga"]] + .44 * v[at["fta"]] + v[at["tov"]] - v[at["oreb"]]
            E["pace"][t], E["rating"][t] = (poss(made[t]) + poss(allow[t])) / 2, allow[t][0] / max(1, poss(allow[t]))
        elif L == "NHL":
            E["pace"][t], E["pen"][t] = made[t][at["sog"]] + allow[t][at["sog"]], S["pen"].get(t, [0, 0])[0] / S["n"][t]
        x = S.get("res", {}).get(t)
        if x and x[2]:
            E["score"][t] = x[0] / x[2]
            if L == "MLB" and x[4] >= 20 and x[2] - x[4] >= 20:
                E["park"][t] = within((x[3] / x[4]) / max(.1, x[5] / (x[2] - x[4])), .8, 1.25)
    for k in ("pace", "rating", "pen"):  # as a ratio to the league average
        m = mid(E[k])
        E[k] = {t: v / m for t, v in E[k].items()} if m else {}
    if sp and L == "NHL":  # Shot Propz's own by-position tables, as a ratio to the average team
        for k, T in sp["t"].items():
            for pos in ("C", "LW", "RW", "D"):
                v = {t: x[pos][0] for t, x in T.items() if pos in x}
                m = mid(v)
                for t in v if m else ():
                    E["sp"][k, t, pos] = v[t] / m
    return E


def lines_of(g, main):
    """[home spread, total, home moneyline, both moneylines] the market has right now: Pinnacle or FanDuel when read in the last four hours, else ESPN's line."""
    x = main.get(g["sport"]) or {}
    q = x.get("games", {}).get(g["id"], {}) if x.get("at") and (NOW - when(x["at"])).total_seconds() < BOOK_AGE else {}
    pick = lambda f: next((v for v in (f(o) for o in (q.get("pinnacle"), q.get("fanduel"), g.get("odds")) if o) if v is not None), None)
    return [pick(lambda o: o.get("spread")), pick(lambda o: o.get("total")), pick(lambda o: (o.get("ml") or [None])[0]), pick(lambda o: o["ml"] if all(o.get("ml") or [None]) else None)]


VOLUME = {"NBA": ["pts", "fg3", "fgm", "fga", "ftm", "fta", "reb", "ast", "stl", "blk", "tov", "fg3a", "oreb", "dreb"], "MLB": COL["MLB"]["S"]}


TIRED = {"NBA": (0, [], 1.5, ["pts", "fg3", "fgm", "fga", "ftm", "fta", "fg3a", "ast"], "scoring, shots and assists"),
         "NHL": (-2, ["g", "a", "ppp"], 2, ["sog"], "shots on goal")}  # second night in a row: the tired team's move and stats, then the opponent's. Minutes and ice time are left alone: this season they did not drop
TRIM = {"NHL": ("toi",), "MLB": ("outs", "k", "h", "tb", "hrr")}  # overs that need a full game, so a heavy favorite in the game keeps them out of Smash Spot
HEAVY = {"NHL": -200, "MLB": -210}
KALSHI_HEAVY = {"NHL": 2 / 3}


def played_days(L, P, games):
    """{team: the days it played or plays}, from the season's game logs and the schedule. A log row belongs to the team most of its players are on, so a traded player can't add days to his new team."""
    votes, out = collections.defaultdict(collections.Counter), collections.defaultdict(set)
    for p in P:
        for x in p["g"]:
            votes[x[0], x[2], x[1]][p["t"]] += 1
    for (day, _, _), v in votes.items():
        out[v.most_common(1)[0][0]].add(day)
    for g in games:
        if g["sport"] == L and not re.search(r"postpon|cancel", g.get("detail") or "", re.I):
            for s in ("home", "away"):
                out[g[s]].add(us_day(g["start"]))
    return out


def back_to_back(g, days):
    """[home, away]: whether each team also played the day before, in US dates."""
    before = (dt.date.fromisoformat(us_day(g["start"])) - dt.timedelta(1)).isoformat()
    return [before in days.get(g[s], ()) for s in ("home", "away")]


def rest_script(L, p, me, opp):
    """Small moves for an NHL skater on the second night in a row, and for a skater or an NBA player who faces such a team. Shaped like game_script."""
    if L not in TIRED or p["k"] != "S":
        return []
    low, mine, up, theirs, word = TIRED[L]
    return ([[f"B2B {low:g}%", low, mine, "second night in a row, so goals and assists are trimmed"]] if me and low else []) + (
        [[f"Facing B2B +{up:g}%", up, theirs, f"the opponent played last night, so {word} go up"]] if opp else [])


def home_kalshi(g, wins):
    """Kalshi's [chance, bid, ask] of the home team winning, or None without prices on both teams."""
    k = {w["team"]: (w["bid"], w["ask"]) for w in wins if w["sport"] == g["sport"] and w.get("kind", "ml") == "ml" and same_game(g, w["ev"])}
    q = [k.get(KTEAM[g["sport"]].get(g[s], g[s])) for s in ("home", "away")]
    return [round((q[0][0] + q[0][1] + 200 - q[1][0] - q[1][1]) / 400, 4), max(q[0][0], round(100 - q[1][1], 1)), min(q[0][1], round(100 - q[1][0], 1))] if all(q) else None


def heavy_favorite(g, main, wins):
    """[team, why] when one side is such a favorite that players may come off early, else None. Pinnacle's moneyline first, then FanDuel's, then ESPN's; for the NHL, Kalshi's chance counts too."""
    L = g["sport"]
    if L not in HEAVY:
        return None
    ml = lines_of(g, main)[3]
    for i, s in enumerate(("home", "away")):
        if ml and ml[i] is not None and ml[i] <= HEAVY[L]:
            return [g[s], f"{ml[i]:g} on the moneyline"]
    k = home_kalshi(g, wins) if L in KALSHI_HEAVY else None
    for s, c in (("home", k[0]), ("away", 1 - k[0])) if k else ():
        if c >= KALSHI_HEAVY[L] - 1e-9:
            return [g[s], f"{c * 100:.0f}% to win on Kalshi"]
    return None


def roles(L, P, gone):
    """The players a game script moves most, by team: NBA starters, NHL top-six forwards and first power-play defensemen. Injured players are passed over."""
    out, by = {}, collections.defaultdict(list)
    for p in P:
        if p["k"] == "S" and "few" not in p and p["id"] not in gone:
            by[p["t"]].append(p)
    if L == "NBA":
        for v in by.values():
            out.update({p["id"]: "starter" for p in sorted(v, key=lambda p: -p["u"])[:5] if p["u"] >= 24})
    elif L == "NHL":
        pp = COL["NHL"]["S"].index("pptoi")
        for v in by.values():
            out.update({p["id"]: "top6" for p in sorted((p for p in v if p["p"] != "D"), key=lambda p: -p["u"])[:6]})
            out.update({p["id"]: "pp1" for p in sorted((p for p in v if p["p"] == "D"), key=lambda p: -p["a"][pp])[:1] if p["a"][pp] >= 1.5})
    return out


# ---------------------------------------------------------------- games without a key teammate
MISSED = 3       # games without the teammate before the projection may move
MOST = .10       # and the most it may move
VOLUME_WORD = {"NBA": "minutes", "NHL": "minutes of ice time", "NFL": "passes, targets and carries", "MLB": "plate appearances"}


def names(v):
    v = list(v)
    return ", ".join(v[:-1]) + " and " + v[-1] if len(v) > 1 else v[0]


def key_players(L, P, S):
    """Positions in P of the players whose absence changes a team: NBA 24+ minutes, NHL 17+ minutes, the first NFL quarterback, back, receiver
    and tight end, and MLB everyday hitters in their team's top four by OPS or RBI."""
    by, out = collections.defaultdict(list), collections.defaultdict(list)
    for i, p in enumerate(P):
        if p["k"] == "S":
            by[p["t"]].append(i)
    c = COL[L]["S"].index
    for t, v in by.items():
        if L in ("NBA", "NHL"):
            out[t] = [i for i in v if P[i]["u"] >= (24 if L == "NBA" else 17)]
        elif L == "NFL":
            for pos, stat in (("QB", "att"), ("RB", "car"), ("WR", "tgt"), ("TE", "tgt")):
                q = [i for i in v if P[i]["p"] == pos and P[i]["a"][c(stat)] >= 2]
                out[t] += sorted(q, key=lambda i: -P[i]["a"][c(stat)])[:1]
        else:
            q = [i for i in v if P[i]["u"] >= 3 and P[i]["c"] >= S["n"].get(t, 0) / 2]
            ops = lambda i: (lambda a: (a[c("h")] + a[c("bb")]) / max(.1, a[c("ab")] + a[c("bb")]) + a[c("tb")] / max(.1, a[c("ab")]))(P[i]["a"])
            out[t] = sorted({*sorted(q, key=lambda i: -ops(i))[:4], *sorted(q, key=lambda i: -P[i]["a"][c("rbi")] * P[i]["c"])[:4]})
        out[t].sort(key=lambda i: -P[i]["u"])
    return out


def without(L, P, S, is_out):
    """{player: his games without each key teammate who is out tonight}, from the season logs already read. A game counts when the team played,
    the teammate had joined it and has no line in the box score. Partial games are left out on both sides."""
    votes = collections.defaultdict(collections.Counter)  # which team played the game behind each log row, by whose players have it
    for p in P:
        if p["k"] == "S":
            for x in p["g"]:
                votes[x[0], x[2], x[1]][p["t"]] += 1
    team = {g: v.most_common(1)[0][0] for g, v in votes.items()}
    played, keys, out = collections.defaultdict(set), key_players(L, P, S), {}
    for g, t in team.items():
        played[t].add(g)
    for t, star in keys.items():
        gone = [k for k in star if is_out(P[k], k)][:4]
        if not gone:
            continue
        on, off = {}, {}
        for k in gone:
            mine = {(x[0], x[2], x[1]) for x in P[k]["g"]}
            here = sorted(g[0] for g in mine & played[t])
            if not here:
                continue  # he has not played for this team, so there is nothing to compare
            since = here[0] if mine - played[t] or len(P[k]["g"]) >= (45 if L == "MLB" else 90) else ""
            on[k] = {(x[0], x[2], x[1]) for i, x in enumerate(P[k]["g"]) if i not in P[k]["cut_all"]} & played[t]
            off[k] = {g for g in played[t] - mine if g[0] >= since}
        for i, p in enumerate(P):
            if p["t"] != t or p["k"] != "S" or not on:
                continue
            groups = [[k] for k in on if k != i]
            if len(groups) > 1:
                groups.insert(0, [k for k in on if k != i])  # all of them out together is the closest thing to tonight
            for q in groups:
                a = [x for x in p["kept"] if all((x[0], x[2], x[1]) in off[k] for k in q)]
                b = [x for x in p["kept"] if all((x[0], x[2], x[1]) in on[k] for k in q)]
                if a:
                    mean = lambda v: [sum(c) / len(v) for c in zip(*(x[3:] for x in v))] if v else None
                    out.setdefault(i, []).append(dict(k=q, g=len(a), w=mean(a), o=mean(b), og=len(b)))
    return out


def teammate_move(L, p, splits):
    """[percent, the split behind it] or None: his usual volume moved half of the way to what he does without the teammate, 10% at most."""
    x = next((x for x in splits if x["g"] >= MISSED), None)
    if not x or "few" in p:
        return None
    use = lambda v: sum(q[3] for q in v) / max(1, len(v))
    usual = WINDOW["season"] * p["u"] + WINDOW["l10"] * use(p["kept"][:10]) + WINDOW["l5"] * use(p["kept"][:5])
    if usual <= 0:
        return None
    return [round(within(.5 * (x["w"][0] / usual - 1), -MOST, MOST) * 100, 1), x]


def game_script(L, p, away, line, role):
    """How the expected flow of the game moves this player: [[badge, percent, stats it moves, why]]. line comes from lines_of."""
    spread, total, ml = line[:3]
    mine = None if spread is None else -spread if away else spread  # plus when this team is the underdog
    if L == "NFL" and p["k"] == "S" and mine is not None:
        if mine >= 4 and p["p"] in ("QB", "WR", "TE"):
            v = round(min(9, 5 + (mine - 4) * 2 / 3))  # 5% at +4, up to 9% at +10
            return [[f"Pass Script +{v}%", v, ["att", "cmp", "py"] if p["p"] == "QB" else ["tgt", "rec", "recy"], f"{mine:+g} underdog, so likely to trail and throw more"]]
        if mine <= -6.5 and p["p"] in ("QB", "RB"):
            q = p["p"] == "QB"
            return [["Lead Script -4%" if q else "Lead Script +6%", -4 if q else 6, ["att"] if q else ["car"], f"{mine:+g} favorite, so likely to lead and run more"]]
    if L == "NBA" and role == "starter" and spread is not None:
        if abs(spread) >= 12:
            return [["Blowout Discount -5%", -5, VOLUME[L], f"{abs(spread):g}-point spread, so starters may sit in the 4th quarter"]]
        if abs(spread) <= 4.5 and total and total >= 232:
            return [["Shootout +3.5%", 3.5, VOLUME[L], f"close spread ({abs(spread):g}) and a total of {total:g}"]]
    if L == "NHL" and role and total and total >= 6.5 and ml:
        chance = implied(ml) if not away else 1 - implied(ml)
        if chance < .6:  # an underdog, or no better than about -150
            return [["Empty-Net/Shootout +4%", 4, ["sog", "toi"], f"total of {total:g}, and not a clear favorite"]]
    if L == "MLB":
        if p["k"] == "S" and away:
            return [["Road 9th-Inn AB +4%", 4, VOLUME[L], "the visiting team always bats in the 9th"]]
        if p["k"] == "G" and p["p"] == "SP" and total and total >= 9.5:
            return [["Short Outing -4%", -4, ["outs"], f"total of {total:g}, so starters tend to leave earlier"]]
    return []


def playing_time(hist, games, inj):
    """NHL ice time and NBA minutes from formulas.py: {(league, player id): dict(t=minutes, ...)}. Empty when anything goes wrong, and then the averages
    of build() are used as before. It may never stop the page."""
    try:
        import formulas
        ask, main = [], hist["odds"]["main"]
        for L in ("NHL", "NBA"):
            S, R, first = hist[L], hist.get("rosters", {}).get(L) or {"on": {}}, {}
            squad, big, gone = collections.defaultdict(dict), set(), set()
            for k, p in S["p"].items():
                i, t = k.lstrip("pkd"), R["on"].get(k.lstrip("pkd"), p["t"] if not R["on"] else None)
                if p["k"] != "S" or not t or max(p["c"], key=p["c"].get) == "G" and L == "NHL":
                    continue
                squad[t][i] = p["n"]
                if max(p["c"], key=p["c"].get) in ("C", "F", "PF"):
                    big.add(i)
                if health(inj[L], dict(p, t=t), S["teams"]) == "out":
                    gone.add(i)
            for g in sorted(games, key=lambda g: g["start"]):
                if g["sport"] == L:
                    now = [t for t in (g["home"], g["away"]) if t in S["teams"] and g["state"] == "pre" and first.setdefault(t, g["id"]) == g["id"]]
                    spread, total, _, both = lines_of(g, main)
                    h, a = (implied(both[0]), implied(both[1])) if both else (None, None)
                    ask.append(dict({k: g[k] for k in ("sport", "id", "home", "away", "homeName", "awayName", "start", "state")}, now=now, spread=spread, total=total, p=h / (h + a) if both else None, squad=squad, out=gone, big=big))
        found, said, misses = formulas.run(hist, ask, NOW)
        for x in said:
            note(*x)
        return dict(found=found, misses=misses, f=formulas.VERSION, over=formulas.over)
    except Exception as e:
        note("Playing time formulas", False, f"{type(e).__name__}: {e}. Using the old averages")
        return dict(found={}, misses=[], f=0, over=None)


def minutes_script(L, p, script, tm, out):
    """The moves that are left once the formula has set the minutes: blowouts, close games and missing teammates are already in it. Adds a note when the minutes
    are well off the player's usual. Returns (moves to apply, moves to show)."""
    script = [[*x[:2], [k for k in x[2] if k != "toi"], *x[3:]] for x in script if not (L == "NBA" and x[0].startswith(("Blowout", "Shootout")))]
    use = lambda v: sum(q[3] for q in v) / max(1, len(v))
    usual = WINDOW["season"] * p["u"] + WINDOW["l10"] * use(p["kept"][:10]) + WINDOW["l5"] * use(p["kept"][:5])
    pct = round((tm["t"] / max(.1, usual) - 1) * 100, 1)
    if abs(pct) < 1:
        return script, script
    why = f"{tm['t']:.1f} {VOLUME_WORD[L]} projected, next to {usual:.1f} usually" + (f", with {names(out)} out" if out else "")
    return script, script + [[f"{'Ice time' if L == 'NHL' else 'Minutes'} {pct:+g}%", pct, [c for c in COL[L]["S"] if c != "pm"], why, int(bool(out))]]


def model_projection(L, E, p, g, team, opp, rival=None, script=(), tm=None):
    """The parts of a player's next game as lines of stats: base, def, env, h2h, side and the weighted total."""
    c, away, G = COL[L][p["k"]], g["home"] != team, p["kept"]
    n, use = len(c), p["k"] == "S" and L in ("NBA", "NHL")
    part = lambda rows, j: sum(x[4 + j] for x in rows) / len(rows)
    ten, five = G[:10], G[:5]
    w = WINDOW["season"], WINDOW["l10"], WINDOW["l5"]
    if use:  # what the player does per minute, times the minutes expected
        m10, m5 = (max(.1, sum(x[3] for x in q)) for q in (ten, five))
        mins = w[0] * p["u"] + w[1] * m10 / len(ten) + w[2] * m5 / len(five)
        base = [(w[0] * p["a"][j] / max(.1, p["u"]) + w[1] * sum(x[4 + j] for x in ten) / m10 + w[2] * sum(x[4 + j] for x in five) / m5) * mins for j in range(n)]
    else:
        base = [w[0] * p["a"][j] + w[1] * part(ten, j) + w[2] * part(five, j) for j in range(n)]
    # Goals, blocks and other rare numbers are mostly luck over a few games, so those lean on the average player at the position.
    # Points, shots and minutes hardly move.
    usual, played = E["usual"].get(p["p"]), min(p["full"], 25)
    for j in range(n) if usual else ():
        k = 15 if p["k"] == "G" else min(15, max(2 if L == "NFL" else 0, STEADY / max(.05, abs(usual[j]))))
        base[j] = (played * base[j] + k * usual[j]) / (played + k)
    # Opponent: what it allows to this position, next to what it allows overall
    al, mean = E["al"].get(opp, {}).get(p["p"]), E["mean"].get(p["p"])
    against, env = [1.] * n, [1.] * n
    pace, pen = E["pace"].get(opp, 1), E["pen"].get(opp, 1)
    o = g.get("odds") or {}
    if L == "NFL" and o.get("spread") is not None and o.get("total") and E["score"].get(team):
        implied_pts = o["total"] / 2 - o["spread"] / 2 * (-1 if away else 1)
        vegas = within(implied_pts / max(8, E["score"][team]), .7, 1.35)
    else:
        vegas = 1
    pp = within(p["a"][c.index("pptoi")] / max(1, p["u"]), 0, .35) if L == "NHL" and p["k"] == "S" else 0
    for j, k in enumerate(c):
        if k in STILL:
            continue
        v = []
        if (k, opp, p["p"]) in E["sp"]:
            v.append(E["sp"][k, opp, p["p"]])
        elif al and mean and mean[j] > 0:
            v.append(al[j] / mean[j])
        if v and k in SCORING.get(L, ()) and p["k"] == "S":
            if L == "NBA":
                v.append(E["rating"].get(opp, 1))
            elif E["lg"][j] > 0:
                v.append(E["allow"][opp][j] / E["lg"][j] if opp in E["allow"] else 1)
        if L == "MLB" and p["k"] == "S" and rival and k in ("h", "hr", "bb", "k", "tb", "dbl", "tpl"):
            # The pitcher they face: his hits, walks and strikeouts per out, against the average starter
            q, avg = rival["a"], E["mean"].get("SP")
            i = {"bb": 3, "k": 4}.get(k, 1)
            if avg and q[0] > 0 and avg[i] > 0:
                v.append((q[i] / q[0]) / (avg[i] / avg[0]))
        if v:
            against[j] = within(1 + DAMPEN * (sum(v) / len(v) - 1), .7, 1.3)
        if L in ("NBA", "NHL"):
            env[j] = within(pace, .85, 1.15)
            if L == "NHL" and p["k"] == "S" and k in SCORING[L]:  # power plays: this opponent's penalties, by how much of the player's ice time is on them
                env[j] *= 1 + (within(pen, .6, 1.4) - 1) * (1 if k == "ppp" else min(.6, pp * 1.7))
        elif L == "NFL" and p["k"] == "S":
            env[j] = 1 + (vegas - 1) * (1 if k in ("ptd", "rtd", "retd") else .4 if k in ("py", "ry", "recy", "lrec", "lrush") else .2 if k in ("rec", "cmp", "att", "tgt", "car") else 0)
        elif L == "NFL" and p["k"] == "K":
            env[j] = 1 + (vegas - 1) * .5
        elif L == "MLB":
            env[j] = 1 + (E["park"].get(g["home"], 1) - 1) * PARK.get(k, 0)
    # This opponent, and home or away. Both are pulled toward the baseline, so a few games can't carry them
    # Meetings go back three seasons. An older one counts for less, and is moved to today's minutes, because roles change
    met, side = p["met"] if "met" in p else [[*x, 0] for x in G if x[2] == opp], [x for x in G if bool(x[1]) == away]
    ha = [(sum(x[4 + j] for x in side) + 6 * base[j]) / (len(side) + 6) for j in range(n)]
    h2h = None
    if len(met) >= 2:
        w8 = [AGED.get(x[4 + n], .35) for x in met]
        fit = [within(mins / max(1, x[3]), .5, 2) if use and x[4 + n] else 1 for x in met]
        h2h = [(sum(w * f * x[4 + j] for w, f, x in zip(w8, fit, met)) + 4 * base[j]) / (sum(w8) + 4) for j in range(n)]
    split = [(a + b) / 2 for a, b in zip(h2h, ha)] if h2h else ha
    out = {"base": base, "def": [a * b for a, b in zip(base, against)], "env": [a * b for a, b in zip(base, env)], "split": split}
    total = [sum(FACTOR[q] * out[q][j] for q in FACTOR) for j in range(n)]
    for _, pct, stats, *_ in script:
        total = [x * (1 + pct / 100) if k in stats else x for x, k in zip(total, c)]
    if tm and use:  # the same rates over the minutes the formula expects tonight
        q, fixed = within(tm["t"] / max(.1, mins), .5, 2), {"toi": tm["t"], "pptoi": tm.get("pp")}
        on = lambda v: v and [fixed[k] if fixed.get(k) is not None else x if k == "pm" else x * q for x, k in zip(v, c)]
        out, h2h, ha, total = {k: on(v) for k, v in out.items()}, on(h2h), on(ha), on(total)
    return dict(out, h2h=h2h, side=ha, met=len(met), total=total)


def matchup(L, line, al, mean):
    s = SET[L][2]
    if not al or not mean or not s:
        return line
    return [x * min(1.35, max(.65, 1 + s * (a / m - 1))) if m > 0 else x for x, a, m in zip(line, al, mean)]


def root(x):
    """A square root that never fails: a variance that comes out just below zero counts as zero."""
    return math.sqrt(max(0.0, x))


def chance_over(m, var, line):
    """Chance of going over: a bell curve for big totals, a counting distribution for small ones. A tie on a whole number is left out."""
    m, var = max(m, .02), max(var, .02)
    if m <= 12:
        var = max(var, m * 1.02)
    tie = float(line).is_integer()
    if m > 12:
        up = .5 * math.erfc((line + (.5 if tie else 0) - m) / root(2 * var))
        lo = .5 * math.erfc((m - line + (.5 if tie else 0)) / root(2 * var))
        return up / (up + lo)
    r = m * m / (var - m)
    q = r / (r + m)
    x = q ** r
    under = push = 0
    for i in range(int(line) + 1):
        if i:
            x *= (r + i - 1) / i * (1 - q)
        if tie and i == line:
            push = x
        else:
            under += x
    return max(0, 1 - under - push) / (1 - push)


def spread(L, p, key, phi, m):
    """How much this stat swings for this player: their own last 20 games, steadied by what is usual for the stat."""
    vec = [MARKETS[L][key][2].get(c, 0) for c in COL[L][p["k"]]]
    x = [dot(vec, g[4:]) for g in p["f"]]
    a = sum(x) / len(x)
    own = sum((q - a) ** 2 for q in x) / (len(x) - 1) if len(x) > 1 else 0
    return max(0.0, own * len(x) + 8 * phi * max(0.0, m)) / (len(x) + 8)  # a plus/minus projection can be below zero, a swing can't


def log_chance(m, var, line):
    """Our own chance of going over, from game logs. Pulled most of the way to even: on 12,301 past NBA lines
    the raw number was far too sure of itself, and about a third of its lean matched what really happened."""
    c = min(.99, max(.01, chance_over(m, var, line)))
    return 1 / (1 + math.exp(-.36 * math.log(c / (1 - c))))


def hit_rate(p, vec, line, side, n):
    """[times this side won, games] over the last n games in the log."""
    x = [dot(vec, g[4:]) for g in p["g"][:n]]
    return [sum(q > line if side == "Over" else q < line for q in x), len(x)]


def mean_at(line, p, ratio):
    """The average whose chance of going over this line is p."""
    a, b = .01, max(6, line * 6)
    for _ in range(50):
        m = (a + b) / 2
        a, b = (m, b) if chance_over(m, ratio * m, line) < p else (a, m)
    return (a + b) / 2


def shift(line0, p0, ratio, line):
    """Carries a chance from one line to another: finds the average that agrees with it at line0, then reads the new line."""
    m = mean_at(line0, p0, ratio)
    lg = lambda x: math.log(min(.99, max(.01, x)) / (1 - min(.99, max(.01, x))))
    c = lg(chance_over(m, ratio * m, line)) + lg(p0) - lg(chance_over(m, ratio * m, line0))  # no average fits exactly where the bell curve takes over, so start from the price itself
    return min(.985, max(.015, 1 / (1 + math.exp(-c))))


def fair_over(M, line, ratio, skip=None):
    """Fair chance of going over: (chance, where it came from, whether it is a real price for this line).
    Order: Pinnacle or FanDuel without their margin at this exact line, main or alternate, then Kalshi, then a one-sided
    FanDuel price at this line, then a book's nearest line."""
    books = [(n, M.get(k)) for n, k in (("Pinnacle", "pin"), ("FanDuel", "fd")) if n != skip and M.get(k)]
    for n, b in books:
        if b[0] == line:
            return b[1], n, True
    other = [q for q in M.get("alt") or [] if q[0] == line and q[4] != skip]
    for q in other:
        if q[3]:
            return q[1], q[4], True
    s = M.get("k") or []
    lo, hi = [x for x in s if x[0] <= line], [x for x in s if x[0] >= line]
    if lo and hi:
        a, b = lo[-1], hi[0]
        if a[0] == line:
            return a[1], "Kalshi", True
        la, lb = (math.log(x / (1 - x)) for x in (a[1], b[1]))
        return 1 / (1 + math.exp(-(la + (lb - la) * (line - a[0]) / (b[0] - a[0])))), "Kalshi", True
    if other:
        return other[0][1], other[0][4] + ", one-sided price", False
    for n, b in books:
        if abs(b[0] - line) <= max(1, .12 * line):
            return shift(b[0], b[1], ratio, line), f"{n}, from its {b[0]:g} line", True
    if s:
        x = (lo or hi)[-1 if lo else 0]
        return shift(x[0], x[1], ratio, line), "Kalshi, stretched past its last price", False
    for n, b in books:  # a goblin or a demon can sit far from the only line a book has
        return shift(b[0], b[1], ratio, line), f"{n}, stretched from its {b[0]:g} line", False
    return None


def anchor(M):
    """The line our own chance starts from, with its chance of going over: a sportsbook's main line, Kalshi's strike nearest to even,
    or PrizePicks' standard line, which is set near even."""
    b = M.get("pin") or M.get("fd")
    if b:
        return b[0], b[1]
    if M.get("k"):
        return tuple(min(M["k"], key=lambda q: abs(q[1] - .5))[:2])
    return (M["std"], .5) if M.get("std") is not None else None


def model_at(L, p, key, phi, m, line, M):
    """Our own chance of going over. It starts at the known line and moves 36% of the way to our projection. On 20,344 past NBA lines far
    from even this came out right (said 24, 33, 75 and 85%, got 24, 33, 76 and 85%), where the raw projection was too sure of itself."""
    var, a = spread(L, p, key, phi, m), anchor(M)
    if not a or key == "pm":
        return log_chance(m, var, line)
    ratio = var / max(.1, m)
    m0 = mean_at(*a, ratio)
    m1 = m0 + .36 * (max(m, .02) - m0)
    return min(.985, max(.015, chance_over(m1, ratio * m1, line)))


def margin_of_error(L, p, key, phi, m):
    """The standard error behind a projection: the player's game-to-game swing, divided by the square root of the games it is read from."""
    return root(spread(L, p, key, phi, m) / max(1, len(p["f"])))


def sort_board(rows, near):
    """PrizePicks lines of one player and prop, split into [standard, goblins, demons]. rows: (line, time, side, tag). Tags come from the feed. Where
    there are none, the lines are compared: below the standard line is a goblin, above it a demon."""
    rows = sorted(rows, key=lambda x: x[1], reverse=True)
    latest = lambda q: [x for x in q if x[1] == q[0][1]] if q else []
    s, rest = latest([x for x in rows if x[3] == "S"]), latest([x for x in rows if x[3] != "S"])
    std = min(s, key=lambda x: abs(x[0] - near)) if s else None
    mid, seen, out = std[0] if std else near, {std[0]} if std else set(), {"G": [], "D": []}
    for line, at, side, tag in rest + [(x[0], x[1], x[2], "A") for x in s if abs(x[0] - mid) > max(1, .06 * mid)]:
        if line in seen:
            continue
        seen.add(line)
        tag = tag if tag != "A" else "G" if line < mid else "D"
        out[tag].append((line, at, side or ("O" if (line < mid) == (tag == "G") else "U")))
    return std and std[:3], sorted(out["G"]), sorted(out["D"])


def no_vig(o, u):
    return implied(o) / (implied(o) + implied(u))


# ---------------------------------------------------------------- graded results
LOG_FILE = os.path.join(HERE, "picks_log.json")
KEEP_DAYS = 60  # older graded picks are folded into the records, so the file stays small enough to load on a phone
TIERS = {"smash_spot": "Smash Spot", "core_play": "Core Play", "floor_clear": "Floor Clear", "good_lean": "Good Lean"}
MINUTES = lambda p: p["league"] in ("NBA", "NHL") and p["prop_type"] != "sv"  # props that depend on the playing time formulas of 1 January 2027
GROUPS = {"overall": lambda p: True, **{k: lambda p, name=name: p["tier"] == name for k, name in TIERS.items()},
          "old_minutes": lambda p: MINUTES(p) and "f" not in p, "new_minutes": lambda p: MINUTES(p) and bool(p.get("f"))}


RULES = 2                             # goes up when the tier rules change, so the picks already logged are sorted again
SMASH_CHANCE, SMASH_RATING = .545, 8.5  # a Smash Spot needs one of these
BLOWOUT = {"NBA": 13.5, "NFL": 14}      # starters may sit late, so no over is a Smash Spot at a spread this big


def tier_of(rating, clear):
    """The tier of a play that has nothing to do with a Smash Spot."""
    return "Core Play" if rating >= 8 or rating >= 7.5 and clear else "Floor Clear" if clear else "Good Lean" if rating >= 7 else None


def moved_tier(rating, clear):
    """Where an over goes when it could have been a Smash Spot but is not the player's one."""
    return "Core Play" if rating >= 7.5 else "Good Lean" if rating >= 7 else "Floor Clear" if clear else None


def assign_tiers(plays):
    """Sets every play's tier. An over can be a Smash Spot when the player is in one or it is rated 9.0 or more. It then needs a fair chance of
    54.5% or a rating of 8.5, and each player gets one a game: the over with the best fair chance. A questionable player gets a Core Play instead, and so does an over that needs a full game (TRIM) in a game with a heavy favorite. A play that fits no tier gets None."""
    could = collections.defaultdict(list)
    for x in plays:
        tags, rating = x.get("qualifiers") or x.get("tags") or [], x["rating"] or 0
        x["tier"] = tier_of(rating, "Floor Clear" in tags)
        if x["side"] == "Over" and ("Smash Spot" in tags or rating >= 9):
            could[x["league"], x["game_id"], x["player_id"]].append(x)
            x["tier"] = moved_tier(rating, "Floor Clear" in tags)
    for mine in could.values():
        fit = [x for x in mine if x["chance"] >= SMASH_CHANCE or (x["rating"] or 0) >= SMASH_RATING]
        if fit:
            best = max(fit, key=lambda x: (x["chance"], x["rating"] or 0, x["prop_type"]))
            best["tier"] = "Core Play" if best.get("gtd") or best.get("trim") or abs(best.get("spread") or 0) >= BLOWOUT.get(best["league"], 1e9) else "Smash Spot"
    return plays


def sort_old_picks(log):
    """Sorts picks logged under older tier rules by today's. Before tiers, a Smash Spot was noted on one prop, so it is first copied to the player's other overs in that game."""
    if log.get("rules") == RULES:
        return
    key = lambda p: (p["league"], p["game_id"], p["player_id"])
    spots = {key(p) for p in log["picks"] if "Smash Spot" in p["qualifiers"]}
    for p in log["picks"]:
        if p["side"] == "Over" and key(p) in spots and "Smash Spot" not in p["qualifiers"]:
            p["qualifiers"].append("Smash Spot")
    assign_tiers(log["picks"])
    log["rules"] = RULES


def load_log():
    if os.path.exists(LOG_FILE):
        with open(LOG_FILE, encoding="utf-8") as h:
            log = json.load(h)  # an unreadable log raises here, so it is never replaced by an empty one
        if not isinstance(log.get("picks"), list):
            raise ValueError("picks_log.json has no list of picks")
        sort_old_picks(log)
        return log
    return {"rules": RULES, "summary": {}, "picks": []}


def save_log(log):
    """One pick a line, so a change is easy to read on GitHub."""
    row = lambda x: json.dumps(x, ensure_ascii=False, separators=(",", ":"))
    with open(LOG_FILE + ".tmp", "w", encoding="utf-8") as h:
        games = ",\n".join(row(k) + ":" + row(v) for k, v in log.get("game_snapshots", {}).items())
        h.write('{"rules":' + row(log["rules"]) + ',\n"summary":' + row(log["summary"]) + ',\n"archive":' + row(log.get("archive", {})) + ',\n"game_summary":' + row(log.get("game_summary", {})) + ',\n"game_archive":' + row(log.get("game_archive", {})) + ',\n"game_snapshots":{\n' + games + '\n},\n"picks":[\n' + ",\n".join(map(row, log["picks"])) + "\n]}\n")
    os.replace(LOG_FILE + ".tmp", LOG_FILE)


def grade_over(past, met, line, rank, of):
    """The page's 1 to 10 rating for an over: last 10 games 45%, matchup 35%, head to head 20%. The same sum as gradeOver in the page."""
    def part(v, w):
        return ((sum(x > line for x in v) + sum(x == line for x in v) / 2 + 2) / (len(v) + 4), w) if v else None
    ps = [part(past[:10], .45), part(met, .2), (1 - (rank - 1) / (of - 1), .35) if rank and of > 1 else None]
    if len(past[:10]) < 5:
        return None
    ps = [x for x in ps if x]
    x = sum(a * w for a, w in ps) / sum(w for _, w in ps)
    return math.floor((1 + 9 * min(1, max(0, (x - .2) / .6))) * 10 + .5) / 10


def grade_ice(chance):
    """The rating of an ice time over when the formula gives its chance: on the same scale, 50% is 5.5, 60% is 7.0 and 80% is 10. Form and matchup say little about ice time."""
    return math.floor((1 + 9 * min(1, max(0, (chance - .2) / .6))) * 10 + .5) / 10


# Props nobody prices are built from what the market does price: its averages replace ours, and the numbers that go with them move along.
# {stat: (the priced prop that moves it, how much of the move it takes)}. The shares come from 4,079 NBA and 956 NFL player games with Kalshi prices an hour before the start
FOLLOWS = {"NBA": {"pts": ("pra", 1), "reb": ("pra", 1), "ast": ("pra", 1), "fgm": ("pts", 1), "ftm": ("pts", 1), "fta": ("pts", 1), "fga": ("pts", .5), "fg3": ("pts", .5), "fg3a": ("fg3", .5), "oreb": ("reb", 1), "dreb": ("reb", 1), "tov": ("pts", .5)},
           "NHL": {"g": ("pts", 1), "a": ("pts", 1), "ppp": ("pts", 1)},
           "NFL": {"recy": ("rec", 1), "rec": ("recy", 1), "tgt": ("rec", 1), "retd": ("recy", .5), "lrec": ("recy", .5), "ry": ("car", 1), "car": ("ry", .5), "rtd": ("ry", .5), "lrush": ("ry", .5), "ptd": ("py", 1), "cmp": ("py", 1), "att": ("py", .5)},
           "MLB": {"r": ("hrr", 1), "rbi": ("hrr", 1)}}


SKEW = {"NFL": {"recy": 1.15, "ry": 1.15}}  # a few long gains pull the average of these above the line that is even money: 34.7 yards against 29.1 and 48.5 against 42.0 in those games


def from_market(L, cols, line, price):
    """A projected line of stats with the market's averages in it, or None when the market prices nothing for the player. price: a prop's average, or None."""
    own, out, seen = dict(zip(cols, line)), dict(zip(cols, line)), {}
    for k in cols:
        if k in MARKETS[L] and MARKETS[L][k][2] == {k: 1}:
            m = price(k)
            if m is not None:
                out[k] = seen[k] = m * SKEW.get(L, {}).get(k, 1)
    for k, (by, share) in FOLLOWS.get(L, {}).items():
        if k in own and k not in seen and share:
            m, mine = seen.get(by), dot([MARKETS[L][by][2].get(c, 0) for c in cols], line)
            m = price(by) if m is None else m
            if m is not None and mine > .05:
                out[k] = own[k] * within(m / mine, .3, 2.5) ** share
                seen.setdefault("~" + k, 1)
    return [round(out[c], 3) for c in cols] if seen else None


def headline(L, p):
    """The prop that carries a Smash Spot even when nothing else about it qualifies. The spot is about fantasy points, so that comes first, then the position's main stat."""
    if p["k"] == "G":
        return ["sv"] if L == "NHL" else ["k"]
    return ["fs", {"NBA": "pts", "NHL": "sog", "MLB": "h", "NFL": {"QB": "py", "RB": "ry"}.get(p["p"], "recy")}[L]]


def props_to_log(rated, smash):
    """Turns the board's rated lines into the shape lock_qualifying_picks reads. The rating is for the over, so an under has none.
    An over and an under on one prop are separate picks. A Smash Spot belongs to a player, so it goes on every over of theirs that
    qualifies anyway, plus their headline prop. There is no limit on props per player."""
    spot, hot = {}, {(x["sport"], x["p"], x["game"]) for x in smash}
    for x in smash:
        have = [r for r in rated if r["league"] == x["sport"] and r["p"] == x["p"] and r["game_id"] == x["game"]]
        one = next((r for k in headline(x["sport"], have[0]["player"]) for r in have if r["prop_type"] == k), None) if have else None
        if one:
            spot[id(one)] = True
    out = []
    for r in rated:
        base = {k: r[k] for k in ("date", "league", "game_id", "player_id", "player_name", "team", "opponent", "prop_type", "prop", "line", "line_from", "game_status", "spread", "gtd", "trim", "m")} | {"f": r.get("f")}
        for side, clear, rating, smashed in (("Over", r["low"] > r["line"], r["rating"], id(r) in spot or (r["league"], r["p"], r["game_id"]) in hot and (r["low"] > r["line"] or (r["rating"] or 0) >= 7)), ("Under", r["high"] < r["line"], None, False)):
            tags = ["Floor Clear"] * clear + ["Smash Spot"] * smashed
            out.append(dict(base, side=side, rating=rating, tags=tags, chance=round(r["over"] if side == "Over" else 1 - r["over"], 4)))
    return assign_tiers(out)


def qualifies_for_log(play):
    """The reasons a play is logged: rated 7.0 or more, a Floor Clear, or a Smash Spot."""
    rating, tags = float(play.get("rating") or 0), " ".join(play.get("tags", [])).lower()
    return [f"Rating {rating:.1f}/10"] * (rating >= 7) + ["Floor Clear"] * ("floor clear" in tags) + ["Smash Spot"] * ("smash spot" in tags)


def lock_qualifying_picks(current_props):
    """Adds qualifying plays to picks_log.json. The line and rating follow the board until the game starts, then stay as they are.
    A pick that stops qualifying before the start is kept as it last qualified, so a bad one can't quietly disappear."""
    log, now = load_log(), stamp()
    have, new, seen = {p["pick_id"]: p for p in log["picks"]}, 0, {}
    for x in current_props:
        why = qualifies_for_log(x)
        if not x["tier"] or x["game_status"] != "pre":
            continue
        i = f"{x['league']}_{x['game_id']}_{x['player_id']}_{x['prop_type']}" + ("_under" if x["side"] == "Under" else "")
        live = dict(date=x["date"], team=x["team"], opponent=x["opponent"], line=float(x["line"]), line_from=x["line_from"], rating=float(x["rating"] or 0), chance=x["chance"], qualifiers=why, tier=x["tier"], spread=x["spread"], gtd=x["gtd"], trim=x["trim"], updated_at=now, **({"f": x["f"]} if x.get("f") is not None else {}))  # f: which playing time formula was used, 0 for none
        if i not in have:
            have[i] = dict(pick_id=i, league=x["league"], game_id=str(x["game_id"]), player_id=str(x["player_id"]), player_name=x["player_name"], prop_type=x["prop_type"], prop=x["prop"], side=x["side"],
                           actual=None, dnp=False, grade="PENDING", locked_at=now, **live)
            new += 1
        elif have[i]["grade"] == "PENDING":
            have[i].pop("f", None)
            have[i].update(live)
        seen[i] = have[i]
    # A pick that has dropped off the board gives up its Smash Spot once another of the player's props holds it
    key = lambda p: (p["league"], p["game_id"], p["player_id"])
    taken = {key(p) for p in seen.values() if p["tier"] == "Smash Spot"}
    for i, p in have.items():
        if i not in seen and p["grade"] == "PENDING" and p["tier"] == "Smash Spot" and key(p) in taken:
            p["tier"] = moved_tier(p["rating"], "Floor Clear" in p["qualifiers"])
    log["picks"] = list(have.values())
    save_log(log)
    return new


def final_stats(L, game_id, hist):
    """Every player's line from a finished game's ESPN box score, read the same way as the season logs. None while the game is not over."""
    j = espn(f"{LEAGUE[L]}/summary?event={game_id}")
    c = j["header"]["competitions"][0]
    kind = c["status"]["type"]
    if kind.get("name") in ("STATUS_POSTPONED", "STATUS_CANCELED"):
        return {"off": True}
    if not kind.get("completed"):
        return None
    box = blank(L, 0)
    box["pos"] = hist[L].get("pos", {})
    if not add_game(L, box, j) or not box["p"]:
        return None  # final, but the box score is not up yet
    return {"day": us_day(c["date"]), "p": {(i.lstrip("pkd"), p["k"]): p["g"][0] for i, p in box["p"].items()}}


def result_of(pick, game, snaps):
    """What the player did: a number, "DNP", or None when it can't be known yet."""
    L, (_, kind, weights, *_) = pick["league"], MARKETS[pick["league"]][pick["prop_type"]]
    if game.get("off"):
        return "DNP"
    row = game["p"].get((pick["player_id"], kind))
    if row and (row[3] or L not in ("NBA", "NHL")):
        return round(dot([weights.get(c, 0) for c in COL[L][kind]], row[4:]), 2)
    if L == "NFL" and kind == "S":
        # ESPN leaves out a receiver who played and was never thrown to. The snap counts, out a day or so later, tell that from not playing
        if any(k.endswith("|" + game["day"]) for k in snaps):
            return 0 if snaps.get(f"{clean(pick['player_name'])}|{game['day']}") else "DNP"
        if (NOW.date() - dt.date.fromisoformat(game["day"])).days < 4:
            return None
    return "DNP"


def tally(picks, old=None):
    old = old or {}
    n = {k: old.get(k, 0) + sum(p["grade"] == g for p in picks) for k, g in (("wins", "WIN"), ("losses", "LOSS"), ("pushes", "PUSH"), ("voids", "VOID"))}
    done = [p["chance"] for p in picks if p["grade"] in ("WIN", "LOSS")]
    n["chances"] = round(old.get("chances", 0) + sum(done), 4)
    total = n["wins"] + n["losses"]
    return dict(n, win_pct=round(n["wins"] / total * 100, 1) if total else 0.0, expected_pct=round(n["chances"] / total * 100, 1) if total else 0.0)  # expected: what our fair chances said before the games


def grade_pending_picks(hist):
    """Grades picks whose games are over, then adds up the records. Returns how many were graded and how many games could not be read."""
    log = load_log()
    snaps = (hist.get("snaps") or {}).get("v") or {}
    due = sorted({(p["league"], p["game_id"]) for p in log["picks"] if p["grade"] == "PENDING" and p["date"] <= us_day(stamp())})

    def read(x):
        try:
            return final_stats(*x, hist)
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            return "bad"

    with ThreadPoolExecutor(8) as ex:
        games = dict(zip(due, ex.map(read, due)))
    n = 0
    for p in log["picks"]:
        game = games.get((p["league"], p["game_id"])) if p["grade"] == "PENDING" else None
        got = result_of(p, game, snaps) if isinstance(game, dict) else None
        if got is None:
            continue
        n += 1
        if got == "DNP":
            p.update(dnp=True, actual=None, grade="VOID")
        else:
            p.update(actual=got, grade="PUSH" if got == p["line"] else "WIN" if (got > p["line"]) == (p["side"] == "Over") else "LOSS")
    first = (NOW.date() - dt.timedelta(KEEP_DAYS)).isoformat()
    old = [p for p in log["picks"] if p["date"] < first and p["grade"] != "PENDING"]
    if old:
        log["archive"] = {k: tally([p for p in old if f(p)], log.get("archive", {}).get(k)) for k, f in GROUPS.items()}
        gone = {p["pick_id"] for p in old}
        log["picks"] = [p for p in log["picks"] if p["pick_id"] not in gone]
    log["picks"].sort(key=lambda p: (p["date"], p["rating"], p["pick_id"]), reverse=True)
    log["summary"] = {**{k: tally([p for p in log["picks"] if f(p)], log.get("archive", {}).get(k)) for k, f in GROUPS.items()}, "updated_at": stamp()}
    save_log(log)
    return n, sum(g == "bad" for g in games.values())


GAME_SIDES = {"sharp": lambda p: p["sharp"], "graded": lambda p: p["model"] in GOOD}
GOOD = ("A+", "A", "A-", "B+", "B")  # the model grades that make a game pick
SNAP = ("book", "odds", "fd", "pin", "odds_at", "fair", "fair_from", "kalshi", "moves", "gap", "split", "grade")


def game_picks(s):
    """The game picks in a snapshot: every side with a Sharp money badge, and every side graded B or higher. One pick when both agree, two when
    the sharp money is on the other side from the grade. The chance is the sportsbook's own, without its margin."""
    out = []
    for kind, x in (s.get("grade") or {}).items():
        one, two = ("Over", "Under") if kind == "total" else (s["home"], s["away"])
        o = next((o for n, o in (("Pinnacle", s.get("pin")), ("FanDuel", s.get("fd")), (s.get("book"), s.get("odds"))) if n == x["book"] and o), None)
        price = (o or {}).get({"ml": "ml", "spread": "spreadOdds", "total": "totalOdds"}[kind])
        sp = (s.get("split") or {}).get(kind)
        for side in dict.fromkeys([x["side"]] * (x["g"] in GOOD) + [x["sharp"]] * bool(x["sharp"])):
            i, same = 0 if side == one else 1, side == x["side"]
            out.append(dict(kind=kind, side=side, line=x["line"] if same or kind != "spread" else -x["line"] or 0, book=x["book"], price=price and price[i], chance=round(no_vig(price[i], price[1 - i]), 4) if price and all(price) else .5,
                            model=x["g"] if same else None, score=x["s"] if same else None, sharp=side == x["sharp"], edge=round(sp[i][1] - sp[i][0], 1) if sp else None, grade="PENDING"))
    return out


def game_result(kind, side, line, home, final):
    """WIN, LOSS or PUSH for one side of a finished game. final is [home, away], overtime and shootout included, as sportsbooks count it."""
    h, a = final
    x = (h + a - line) * (1 if side == "Over" else -1) if kind == "total" else (h - a if side == home else a - h) + (line or 0)
    return "WIN" if x > 0 else "LOSS" if x < 0 else "PUSH"


def closing_lines(j):
    """The last DraftKings line in ESPN's game summary, in the same shape as the schedule's odds."""
    o = next(iter(j.get("pickcenter") or []), None)
    if not o:
        return {}
    t = [o.get(k) or {} for k in ("homeTeamOdds", "awayTeamOdds")]
    odds = dict(ml=[x.get("moneyLine") for x in t], spread=o.get("spread"), spreadOdds=[x.get("spreadOdds") for x in t], total=o.get("overUnder"), totalOdds=[o.get("overOdds"), o.get("underOdds")])
    return dict(book=(o.get("provider") or {}).get("name"), odds=odds) if any(odds["ml"]) or odds["spread"] is not None else {}


def save_games(games):
    """Keeps each game's lines, Kalshi prices, grades and bet splits in picks_log.json. They follow the board until the game starts, then stay
    as they are, and its picks are graded on the final score. Never touches the player picks. Returns games saved, games graded and games that could not be read."""
    log = load_log()
    S, by, saved, graded = log.setdefault("game_snapshots", {}), {g["id"]: g for g in games}, 0, 0
    base = lambda g: dict(league=g["sport"], date=us_day(g["start"]), start=g["start"], home=g["home"], away=g["away"])
    for g in games:
        old = S.get(g["id"])
        if g["state"] != "pre" or not g.get("grade") and old and old["start"] == g["start"]:  # a run with no odds keeps the last ones
            continue
        if NOW < when(g["start"]) and (g.get("grade") or g.get("kalshi")):  # ESPN can say "pre" for a few minutes after the start
            S[g["id"]] = s = dict(base(g), saved_at=stamp(), **{k: g[k] for k in SNAP if g.get(k)})
            s["picks"] = game_picks(s)
            saved += 1
    # Finished games: the score comes from the schedule, or from ESPN's summary once the game has left it
    due = [i for i, s in S.items() if "final" not in s and "off" not in s and when(s["start"]) <= NOW and by.get(i, {"state": "post"})["state"] == "post"]
    bare = [g["id"] for g in games if g["state"] == "post" and g["id"] not in S]  # never seen before the start: the closing line only
    ask = [i for i in due if i not in by] + bare

    def read(i):
        try:
            return espn(f"{LEAGUE[S[i]['league'] if i in S else by[i]['sport']]}/summary?event={i}")
        except (OSError, ValueError, KeyError):
            return None

    with ThreadPoolExecutor(8) as ex:
        got = dict(zip(ask, ex.map(read, ask)))
    for i in due + bare:
        g, j = by.get(i), got.get(i)
        if i in ask and j is None:
            continue
        if g:
            score, word = g["score"], g.get("detail") or ""
        else:
            c = j["header"]["competitions"][0]
            kind, t = c["status"]["type"], {q["homeAway"]: q for q in c["competitors"]}
            word = " ".join(str(kind.get(k) or "") for k in ("name", "detail"))
            if kind.get("state") != "post":
                continue
            score = [num(t[s].get("score")) for s in ("home", "away")]
        if i not in S:
            S[i] = dict(base(g), saved_at=None, picks=[], **closing_lines(j))
        s = S[i]
        if re.search(r"postpon|cancel|suspend|abandon", word, re.I):
            s["off"] = word
        else:
            s["final"] = score
        for p in s["picks"]:
            p["grade"] = "VOID" if "off" in s else game_result(p["kind"], p["side"], p["line"], s["home"], score)
        graded += 1
    # After three days only the picks and the score are kept, and after 60 days only the records
    ago = lambda n: (NOW.date() - dt.timedelta(n)).isoformat()
    done = {i for i, s in S.items() if "final" in s or "off" in s}
    old = [p for i in done if S[i]["date"] < ago(KEEP_DAYS) for p in S[i]["picks"]]
    if old:
        log["game_archive"] = {k: tally([p for p in old if f(p)], log.get("game_archive", {}).get(k)) for k, f in GAME_SIDES.items()}
    for i in done:
        if S[i]["date"] < ago(KEEP_DAYS) or S[i]["date"] < ago(3) and not S[i]["picks"]:
            del S[i]
        elif S[i]["date"] < ago(3):
            for k in SNAP:
                S[i].pop(k, None)
    log["game_snapshots"] = dict(sorted(S.items(), key=lambda x: (x[1]["start"], x[0]), reverse=True))
    log["game_summary"] = {k: tally([p for s in S.values() for p in s["picks"] if f(p)], log.get("game_archive", {}).get(k)) for k, f in GAME_SIDES.items()}
    save_log(log)
    return saved, graded, sum(j is None for j in got.values())


def main():
    t0 = time.time()
    path = lambda f: os.path.join(HERE, f)

    def read(f):
        try:
            with open(path(f), encoding="utf-8") as h:
                return json.load(h)
        except (OSError, ValueError):
            return {}

    def write(f, x):
        with open(path(f) + ".tmp", "w", encoding="utf-8") as h:
            json.dump(x, h, separators=(",", ":"), ensure_ascii=False)
        os.replace(path(f) + ".tmp", path(f))

    hist, old = read("history.json"), read("data.json")
    # 1. Season stats
    for L in LEAGUE:
        try:
            S, new, bad = season(L, hist)
            note(f"ESPN {L} stats", not bad, f"{len(S['ids'])} games in the {S['year']} season, {new} new" + (f", {bad} could not be read" if bad else ""))
        except Exception as e:  # one league must never stop the others
            hist.setdefault(L, blank(L, season_of(L)))
            note(f"ESPN {L} stats", False, f"{type(e).__name__}: {e}. Using the saved numbers")
        write("history.json", hist)
    try:
        mlb_totals(hist["MLB"])
        note("MLB season totals", True, f"{len(hist['MLB']['tot'])} hitters")
    except Exception as e:
        note("MLB season totals", False, f"{type(e).__name__}: {e}")
    try:
        sp = shot_propz(hist)
        note("Shot Propz", True, f"NHL by-position tables, {sp['at']}")
    except Exception as e:
        sp = hist.get("shotpropz")
        note("Shot Propz", False, f"{type(e).__name__}: {e}. " + ("Using the last tables" if sp else "Using ESPN counts instead"))
    write("history.json", hist)
    # 2. Schedules, scores, odds and injuries
    games, inj = [], {}
    for L in LEAGUE:
        try:
            g = schedule(L)
            games += g
            note(f"ESPN {L} schedule", True, f"{len(g)} games, {sum(1 for x in g if x['odds'])} with odds")
        except Exception as e:
            games += [g for g in old.get("games", []) if g["sport"] == L and (NOW - when(g["start"])).total_seconds() < 43200]
            note(f"ESPN {L} schedule", False, f"{type(e).__name__}: {e}")
        try:
            inj[L] = injuries(L)
            note(f"ESPN {L} injuries", True, f"{len(inj[L])} listed")
        except Exception as e:
            inj[L] = (old.get("inj") or {}).get(L, {})
            note(f"ESPN {L} injuries", False, f"{type(e).__name__}: {e}. Using the last list")
    try:
        n, m = nhl_scores(games)
        note("NHL scores", True, f"{n} games on the league's scoreboard, {m} scores used")
    except Exception as e:
        note("NHL scores", False, f"{type(e).__name__}: {e}. Using ESPN scores")
    mlb_next = None
    try:
        nxt = mlb_schedule()
        mlb_next = nxt[0]["start"] if nxt else None
        for x in nxt:
            for g in games:
                if g["sport"] == "MLB" and g["homeName"] == x["home"] and abs((when(g["start"]) - when(x["start"])).total_seconds()) < 7200:
                    for s, p in (("homeStarter", x["hp"]), ("awayStarter", x["ap"])):
                        if p and s not in g:
                            g[s] = [p, "Probable"]
        note("MLB schedule", True, f"next regular-season game {mlb_next[:10]}" if mlb_next else "no games in the next 100 days")
    except Exception as e:
        note("MLB schedule", False, f"{type(e).__name__}: {e}")
    games.sort(key=lambda g: g["start"])
    for L in LEAGUE:
        try:
            R, new = rosters(L, hist, any(g["sport"] == L and g["state"] == "pre" for g in games))
            moved = sum(1 for i, p in hist[L]["p"].items() if R["on"].get(i.lstrip("pkd"), p["t"]) != p["t"])
            note(f"{L} rosters", True, f"{len(R['on'])} players on {len(R['names'])} teams, read {R['at'][11:16]} UTC" + (f", checked against {'nhle.com' if L == 'NHL' else 'mlb.com'}" if R["both"] else "") + f". {moved} changed teams since their last game" + (f". ESPN was out of date for {', '.join(R['odd'][:5])}" if R["odd"] else ""))
        except Exception as e:
            note(f"{L} rosters", False, f"{type(e).__name__}: {e}. " + ("Using the last rosters" if hist.get("rosters", {}).get(L) else "Using each player's last team"))
    try:
        note("NFL snap counts", True, f"{len(snap_counts(hist)['v'])} games by quarterbacks, backs and receivers, from nflverse")
    except Exception as e:
        note("NFL snap counts", False, f"{type(e).__name__}: {e}. " + ("Using the last file" if hist.get("snaps") else "Short receiver games stay in"))
    try:  # players somebody prices a prop on come first
        first = {clean(r[1]) for x in (hist.get("odds") or {}).get("parlay", {}).values() for r in x.get("rows", [])} | {clean(r["player"]) for r in (hist.get("kalshi") or {}).get("props", [])}
        new, waiting, bad, asked = past_meetings(hist, games, first)
        note("Head-to-head", not bad, f"{len(hist['h2h'])} players' past meetings, {new} new" + (f", {asked} old box scores read" if asked else "") + (f". {waiting} more on the next run" if waiting else ""))
    except Exception as e:  # nothing here may stop the page
        hist.setdefault("h2h", {})
        note("Head-to-head", False, f"{type(e).__name__}: {e}. Using the meetings already saved")
    write("history.json", hist)
    active = [L for L in LEAGUE if any(g["sport"] == L and g["state"] == "pre" for g in games)]
    # 3. Kalshi
    props, wins, failed, asked = kalshi(games)
    k = hist.get("kalshi") or {}
    if failed and k.get("at") and (NOW - when(k["at"])).total_seconds() < 5400:  # fill the gaps with the last run's prices
        props += [r for r in k["props"] if (r["sport"], r["stat"]) in failed and (r["sport"], r["stat"]) not in {(q["sport"], q["stat"]) for q in props}]
        wins += [r for r in k["wins"] if (r["sport"], "@" + r.get("kind", "ml")) in failed and (r["sport"], r.get("kind", "ml")) not in {(q["sport"], q["kind"]) for q in wins}]
    kat = k.get("at") if asked and len(failed) == asked else stamp()
    note("Kalshi", not failed, f"{len(props)} player prices and {len(wins)} game prices" + (f". No answer this time for {', '.join(failed.values())}" if failed else ""))
    hist["kalshi"] = {"at": kat, "props": props, "wins": wins}
    write("history.json", hist)
    # 4. The Odds API and ParlayAPI
    try:
        paid_feeds(hist, games)
    except Exception as e:  # nothing here may stop the free feeds
        note("Paid feeds", False, type(e).__name__)
    # 5. Bets against money
    try:
        n = splits(hist, games)
        note("Action Network", True, f"share of bets and money for {len(n)} games, read {hist['splits'].get('at', '')[11:16]} UTC")
    except Exception as e:
        note("Action Network", False, f"{e if isinstance(e, ApiError) else type(e).__name__}. Grades leave out the money split")
    # 6. Match everything
    data = build(hist, sp, games, inj, props, wins, playing_time(hist, games, inj))
    # 7. Log the picks that qualify and grade the ones whose games are over
    rated = data.pop("rated")
    try:
        new = lock_qualifying_picks(props_to_log(rated, data["flags"]["smash"]))
        done, bad = grade_pending_picks(hist)
        note("Graded results", not bad, f"{new} new picks, {done} graded" + (f". {bad} games could not be read, trying again next run" if bad else ""))
    except Exception as e:  # nothing here may stop the page
        note("Graded results", False, f"{type(e).__name__}: {e}. The log was left as it was")
    try:
        kept, done, bad = save_games(games)
        note("Game snapshots", not bad, f"{kept} games saved before the start, {done} finished" + (f". {bad} could not be read, trying again next run" if bad else ""))
    except Exception as e:
        note("Game snapshots", False, f"{type(e).__name__}: {e}. The saved games were left as they were")
    data.update(last_updated=stamp(), seconds=round(time.time() - t0), status=status, mlb_next=mlb_next, kalshi_at=kat, credits={k: {q: v.get(q) for q in ("left", "at", "allow", "spent")} for k, v in hist.get("credits", {}).items()}, forced=FORCE,
                paid_at={"parlay": {L: x.get("at") for L, x in hist["odds"]["parlay"].items()}, "main": {L: x["at"] for L, x in hist["odds"]["main"].items()}})
    write("history.json", hist)
    write("data.json", data)
    print(f"data.json written in {data['seconds']} s:", os.path.getsize(path("data.json")) // 1024, "KB;", {k: len(v) for k, v in data["flags"].items()})


# ---------------------------------------------------------------- bets against money, and game grades
def splits(hist, games):
    """Share of bets and share of money on each side, from Action Network's public betting page. Asked at most every
    25 minutes. If it turns this script away, it is left alone for six hours."""
    H = hist.setdefault("splits", {})
    if H.get("no") and (NOW - when(H["no"])).total_seconds() < 21600:
        raise ApiError("it did not let this script in, trying again later")
    G = H.setdefault("games", {})
    pre = [g for g in games if g["state"] == "pre"]
    for i in [i for i in G if i not in {g["id"] for g in pre}]:
        del G[i]
    if H.get("at") and (NOW - when(H["at"])).total_seconds() < 1500:
        return G
    for L in LEAGUE:
        days = sorted({us_day(g["start"]) for g in pre if g["sport"] == L})[:2]
        for day in days[:1] if L == "NFL" else days:  # the NFL page covers its whole week
            url = f"https://api.actionnetwork.com/web/v2/scoreboard/publicbetting/{L.lower()}?bookIds=15&periods=event"
            try:
                j = get(url + ("" if L == "NFL" else "&date=" + day.replace("-", "")), tries=2)
            except urllib.error.HTTPError as e:
                if e.code in (401, 403, 429):
                    H["no"] = stamp()
                raise ApiError(f"error {e.code}") from None
            for x in j.get("games") or []:
                T = {t.get("id"): t.get("full_name") or t.get("display_name") for t in x.get("teams") or []}
                g = find_game(pre, L, T.get(x.get("home_team_id")), T.get(x.get("away_team_id")), x.get("start_time"))
                M = ((x.get("markets") or {}).get("15") or {}).get("event") or {}
                out = {}
                for kind, name in (("ml", "moneyline"), ("spread", "spread"), ("total", "total")):
                    side = {}
                    for o in M.get(name) or []:
                        who = o.get("side") or ("home" if o.get("team_id") == x.get("home_team_id") else "away")
                        q = o.get("bet_info") or {}
                        side[who] = [(q.get(k) or {}).get("percent") for k in ("tickets", "money")]
                    a, b = (side.get(k) for k in (("over", "under") if kind == "total" else ("home", "away")))
                    if a and b and None not in a + b and all(95 <= a[i] + b[i] <= 105 for i in (0, 1)):
                        out[kind] = [a, b]  # home or over first, each as [bets, money]
                if g and out:
                    G[g["id"]] = out
            time.sleep(1)
    H["at"] = stamp()
    H.pop("no", None)
    return G


WEIGHT = {"gap": 35, "money": 25, "move": 25, "team": 10, "injury": 5}  # how much each part can add to a grade, out of 100
LETTER = ((55, "A+"), (42, "A"), (32, "B+"), (23, "B"), (15, "C+"), (8, "C"), (0, "D"))
SD = {"NFL": (13, 13.5), "NBA": (13.5, 18), "NHL": (2.4, 2.3), "MLB": (4.3, 4.3)}  # how far final margins and totals usually land from expected
HOME = {"NFL": 1.5, "NBA": 2.2, "NHL": .15, "MLB": .1}
FULL_MOVE = {"NFL": (1.5, 2), "NBA": (2, 4), "NHL": (1, .5), "MLB": (1, .5)}  # a spread or total move that earns all of its points
clip = lambda x: max(-1, min(1, x))
bell = lambda z: .5 * math.erfc(-z / root(2))


def grade_game(g, S, split, out):
    """Fills in the game's sportsbook-against-Kalshi gaps, money splits, reverse line movement and a grade for each market.
    Everything is counted toward the home team or the over; a negative total grades the other side."""
    L, k = g["sport"], g.get("kal") or {}
    books = [(n, g.get(b)) for n, b in (("Pinnacle", "pin"), ("FanDuel", "fd")) if g.get(b) and (NOW - when(g["odds_at"])).total_seconds() < BOOK_AGE]
    if g.get("odds"):
        books.append((g.get("book") or "Sportsbook", g["odds"]))
    res = S.get("res", {})
    h, a = res.get(g["home"]), res.get(g["away"])
    known = h and a and min(h[2], a[2]) >= 5
    margin = ((h[0] - h[1]) / h[2] - (a[0] - a[1]) / a[2]) * .6 + HOME[L] if known else None
    points = (h[0] + h[1]) / h[2] / 2 + (a[0] + a[1]) / a[2] / 2 if known else None
    g["gap"], g["split"], g["grade"] = {}, split or {}, {}
    for kind, i, field in (("ml", 0, "ml"), ("spread", 0, "spreadOdds"), ("total", 1, "totalOdds")):
        name, o = next(((n, o) for n, o in books if o.get(field) and all(o[field]) and (kind == "ml" or o.get(kind) is not None)), (None, None))
        if not o:
            continue
        fair, line = no_vig(*o[field]), None if kind == "ml" else o[kind]
        one, two = ("Over", "Under") if kind == "total" else (g["home"], g["away"])
        parts = {}
        # 1. Kalshi against the sportsbook, at the same line
        q = k["ml"] if kind == "ml" and k.get("ml") else next((x[1:] for x in k.get(kind, []) if x[0] == line), None) if kind != "ml" else None
        if q:
            d = (q[0] - fair) * 100
            g["gap"][kind] = dict(v=round(d, 1), vs=name, k=q[0], book=round(fair, 4), line=line, bid=q[1], ask=q[2], wide=q[1] <= fair * 100 <= q[2])
            parts["gap"] = (clip(d / 5), f"Kalshi {q[0] * 100:.1f}% on {one}, {name} {fair * 100:.1f}%")
        # 2. Line movement: most books over 24 hours when ParlayAPI has it, otherwise from the opening line ESPN shows
        m, api = None, {"ml": "h2h", "spread": "spreads", "total": "totals"}[kind]
        x = next((x for x in g.get("moves", []) if x["market"] == api and None not in ((x["pa"], x["pb"]) if kind == "ml" else (x["a"], x["b"]))), None)
        first, now = (g.get("odds") or {}).get("open") or {}, g.get("odds") or {}
        if x:
            m = x["pb"] - x["pa"] if kind == "ml" else x["b"] - x["a"] if kind == "total" else x["a"] - x["b"]
            m, span = (m if kind == "total" or x["home"] else -m), "in 24 hours"
        elif kind == "ml" and first.get("ml") and all(first["ml"]) and all(now["ml"]):
            m, span = (no_vig(*now["ml"]) - no_vig(*first["ml"])) * 100, "since opening"
        elif kind != "ml" and first.get(kind) is not None and now.get(kind) is not None:
            m, span = (now[kind] - first[kind]) * (1 if kind == "total" else -1), "since opening"
        if m is not None:
            full, least = (4, 1) if kind == "ml" else (FULL_MOVE[L][i], .5)
            word = "little or no move" if abs(m) < least else f"{abs(m):.1f} points toward {one if m > 0 else two}".replace(".0 ", " ")
            parts["move"] = (clip(m / full), f"{word} {span}")
        # 3. Share of money against share of bets, and reverse line movement
        sp, rlm = (split or {}).get(kind), None
        if sp:
            d = sp[0][1] - sp[0][0]
            parts["money"] = (clip(d / 20), f"{sp[0][0]:g}% of bets and {sp[0][1]:g}% of money on {one}")
            crowd = 1 if sp[0][0] >= 60 else -1 if sp[1][0] >= 60 else 0
            if m is not None and crowd and m * crowd <= -least:
                rlm = two if crowd > 0 else one
                parts["move"] = (clip(parts["move"][0] - crowd * .5), parts["move"][1] + ", against most bets")
        # 4. Team strength and injuries
        if known:
            z = margin if kind == "ml" else margin + line if kind == "spread" else points - line
            p = bell(z / SD[L][i])
            parts["team"] = (clip((p - fair) / .12), f"season scoring says {p * 100:.0f}% for {one}")
        hurt = [out.get(g[t], 0) for t in ("home", "away")]
        parts["injury"] = (-clip(sum(hurt) / .35) if kind == "total" else clip((hurt[1] - hurt[0]) / .25), f"missing production: {g['home']} {hurt[0] * 100:.0f}%, {g['away']} {hurt[1] * 100:.0f}%")
        s = sum(WEIGHT[n] * v[0] for n, v in parts.items())
        up = 1 if s >= 0 else -1
        d = sp and (sp[0][1] - sp[0][0])
        g["grade"][kind] = dict(g=next(l for n, l in LETTER if abs(s) >= n), s=round(abs(s)), side=one if s >= 0 else two, line=line if kind == "total" or line is None else line * up, book=name, rlm=rlm,
                                sharp=(one if d > 0 else two) if sp and abs(d) >= 10 else None, parts=[[n, round(WEIGHT[n] * parts[n][0] * up), parts[n][1]] if n in parts else [n, None, "no data"] for n in WEIGHT])


def missing(L, P, inj, teams):
    """Share of each team's usual production that is out: only players who were still playing in the last three weeks."""
    top, cut, team = {"NFL": 10, "NBA": 9, "NHL": 18, "MLB": 10}[L], (NOW - dt.timedelta(21)).date().isoformat(), collections.defaultdict(list)
    for p in P:
        if p["k"] == "S":
            off = health(inj, p, teams) == "out" and p["g"] and p["g"][0][0] >= cut
            team[p["t"]].append((max(0, dot(FANTASY[L]["S"], p["a"])), off))
    return {t: min(1, sum(x for x, off in v if off) / max(.1, sum(sorted((x for x, _ in v), reverse=True)[:top]))) for t, v in team.items()}


def build(hist, sp, games, inj, props, wins, pt=None):
    pt = pt or dict(found={}, misses=[], f=0, over=None)
    leagues, lines, mkts, extras, rated = {}, [], [], [], []
    flags = {"power": [], "flex": [], "value": [], "goblin": [], "demon": [], "smash": []}
    odds, snap, t_now = hist["odds"], hist.setdefault("snap", {}), round(NOW.timestamp() / 60)
    young = lambda at: at and (NOW - when(at)).total_seconds() < BOOK_AGE
    seen, missed = set(), {}
    for L in LEAGUE:
        S, cols = hist[L], COL[L]
        teams = {a: S["teams"][a] for a in S["teams"] if S["n"].get(a, 0) >= (3 if L == "NFL" else 8)}
        al = {t: {pos: [round(x / S["n"][t], 3) for x in v] for pos, v in S["al"].get(t, {}).items() if pos not in ("PH", "PR")} for t in teams}
        mean = {}
        for pos in {q for a in al.values() for q in a}:
            v = [a[pos] for a in al.values() if pos in a]
            if len(v) >= .7 * len(al):
                mean[pos] = [sum(c) / len(v) for c in zip(*v)]
        src = [(odds["parlay"].get(L, {}).get("at"), r) for r in odds["parlay"].get(L, {}).get("rows", [])] + [(x["at"], r) for x in odds["props"].values() if x["sport"] == L for r in x["rows"]]
        named = {clean(n) for _, r in src for n in str(r[1]).split(" + ")} | {clean(r["player"]) for r in props if r["sport"] == L}
        R = hist.get("rosters", {}).get(L)
        squad = collections.defaultdict(set)  # everyone on each team today, so a near match is never the wrong Williams
        for t, v in R["names"].items() if R else ():
            squad[t] |= set(v)
        for i, p in S["p"].items() if not R else ():
            squad[p["t"]].add(clean(p["n"]))
        ahead = {g["id"]: (g["home"], g["away"]) for g in games}
        P = build_players(L, S, named | {q for t in squad.values() for q in t for n in named - t if alike(n, q)}, (hist.get("snaps") or {}).get("v") if L == "NFL" else None)
        away_from = {}  # players the feeds may still price who are on no roster
        if R:
            busy = any(g["sport"] == L and g["state"] == "pre" for g in games)
            for p in P:
                t = R["on"].get(p["id"])
                if t:
                    p["t"] = t
                elif busy:
                    away_from[clean(p["n"])] = p["n"]
            P = [p for p in P if R["on"].get(p["id"]) or not busy]
        P = [p for p in P if p["t"] in teams]
        # How much each stat swings from game to game, compared with its average
        phi = {}
        for key, (_, kind, w, _, _) in MARKETS[L].items():
            vec = [w.get(c, 0) for c in cols[kind]]
            r = []
            for p in P:
                if p["k"] == kind and len(p["f"]) >= 8:
                    x = [dot(vec, g[4:]) for g in p["f"]]
                    m = sum(x) / len(x)
                    if m > .3:
                        r.append(sum((q - m) ** 2 for q in x) / (len(x) - 1) / m)
            phi[key] = round(sorted(r)[len(r) // 2], 3) if r else 1.2
        pen = {}
        if L == "NHL":
            for t in teams:
                a = S["pen"].get(t, [0, 0])
                pen[t] = [round(a[0] / S["n"][t], 2), round(a[1] / S["n"][t], 2)]  # penalties taken and drawn a game, near enough per 60
            toi = {i: x["s"][1] for i, x in S["p"].items()}
            for p in P:
                if p["k"] == "S":
                    p["d"] = round(60 * S.get("drawn", {}).get(p["id"], 0) / toi[p["id"]], 2)
        leagues[L] = dict(year=S["year"], teams=teams, al=al, phi=phi, pen=pen, cols=cols, set=SET[L], games=len(S["ids"]), p=P)
        # Next game of each team
        nxt = {}
        for g in games:
            if g["sport"] == L and g["state"] == "pre":
                for t, o in ((g["home"], g["away"]), (g["away"], g["home"])):
                    nxt.setdefault(t, (g, o))
        who = collections.defaultdict(list)
        for i, p in enumerate(P):
            who[clean(p["n"])].append(i)

        E = surroundings(L, S, P, al, mean, sp)
        state = {i: health(inj[L], p, S["teams"]) for i, p in enumerate(P)}
        role = roles(L, P, {p["id"] for i, p in enumerate(P) if state[i] == "out"})
        lost_with = without(L, P, S, lambda p, k: state[k] == "out")
        starter = lambda g, t: g.get(("home" if g["home"] == t else "away") + "Starter")
        lost = {"names": set(), "teams": set(), "props": collections.Counter()}

        @functools.lru_cache(None)
        def find(name, kind, gid=None):
            """The player a feed means: the same name on a team in that game, else the only near match there."""
            n, on = clean(name), [t for t in (ahead.get(gid) or nxt) if t in nxt]
            fits = lambda i: P[i]["k"] == kind and P[i]["t"] in on
            c = [i for i in who.get(n, []) if fits(i)]
            if not c and gid:
                near = {(t, q) for t in on for q in squad[t] if alike(n, q)}
                if len(near) == 1:
                    c = [i for i in who.get(next(iter(near))[1], []) if fits(i)]
            return c[0] if c else None

        # Kalshi's price at every strike, by player and stat
        steps = collections.defaultdict(dict)
        for r in props:
            if r["sport"] == L and r["ask"] - r["bid"] <= 10:
                here = next((g for g, _ in nxt.values() if same_game(g, r["ev"])), None)
                i = here and find(r["player"], MARKETS[L][r["stat"]][1], here["id"])
                g = i is not None and nxt.get(P[i]["t"])
                if g and same_game(g[0], r["ev"]):
                    steps[i, r["stat"]][r["line"]] = [min(.999, max(.001, round((r["bid"] + r["ask"]) / 200, 4))), r["bid"], r["ask"]]
        # Sportsbook and PrizePicks lines, by player and stat
        found, books, ladder = collections.defaultdict(list), collections.defaultdict(dict), collections.defaultdict(dict)
        for at, r in src:  # The Odds API comes second, so its price wins where both have one
            if r[0] == "X":
                key = stat_of(L, r[2]) if r[2] and " + " not in r[1] and len(r) > 6 and not r[6] else None  # a prop name learned since that pull
                if not key:
                    extras.append((L, at, r))
                    lost["props"][r[2]] += " + " not in r[1] and "1" not in r[2] and "2" not in r[2]
                    continue
                r = ["P", r[1], key, *r[3:6]]
            i = find(r[1], "K", r[4]) if r[2] == "fs" and L == "NFL" else None
            if i is not None:
                r = [*r[:2], "kfs", *r[3:]]
            else:
                i = find(r[1], MARKETS[L][r[2]][1], r[4])
            if i is None:
                if r[4] in ahead and r[4] in {g["id"] for g, _ in nxt.values()}:
                    # A prop for a player who is on another team today, or on none, is never given this game's opponent or spread
                    at_ = {P[q]["t"] for q in who.get(clean(r[1]), [])}
                    if at_ & set(ahead[r[4]]):  # the right player, but a prop we keep no log for, such as a goalie's fantasy score
                        lost["props"][f"{MARKETS[L][r[2]][0]} ({'goalie' if L == 'NHL' else 'other position'})"] += 1
                    elif at_ or clean(r[1]) in away_from:
                        lost["teams"].add(f"{r[1]}: priced for {' at '.join(reversed(ahead[r[4]]))}, on {', '.join(sorted(at_)) or 'no roster'}")
                    else:
                        lost["names"].add(r[1])
                continue
            if nxt[P[i]["t"]][0]["id"] != r[4]:
                continue
            if r[0] == "P":
                found[i, r[2]].append((r[3], at, r[5], r[6] if len(r) > 6 else "S"))
            elif young(at):
                old = books[i, r[2]].get(r[0])
                p = round(no_vig(r[5], r[6]) if r[6] else implied(r[5]) / ONE_SIDED, 4)
                before = ladder[i, r[2]].get((r[0], r[3]))
                if not before or bool(r[6]) >= bool(before[3]):
                    ladder[i, r[2]][r[0], r[3]] = [r[3], p, r[5], r[6], "Pinnacle" if r[0] == "N" else "FanDuel", at]
                if not r[6]:
                    continue
                if not old or at > old[4] or at == old[4] and abs(p - .5) < abs(old[1] - .5):  # the main line is the one nearest to even
                    books[i, r[2]][r[0]] = [r[3], p, r[5], r[6], at]
        # Every player with a game ahead: the parts of the projection, each as a line of stats
        ix = {(p["id"], p["k"]): i for i, p in enumerate(P)}
        days = played_days(L, P, games)
        for g in games:
            if g["sport"] == L and g["state"] == "pre":
                g["b2b"], g["heavy"] = back_to_back(g, days) if L in TIRED else [False, False], heavy_favorite(g, odds["main"], wins)
        for p in P:
            if p["t"] in nxt:
                g, opp = nxt[p["t"]]
                st = starter(g, opp) if L == "MLB" else None
                # Head to head: this season's log, then the seasons before it
                old = (hist.get("h2h", {}).get(f"{L}|{p['id']}|{opp}") or {}).get(p["k"], [])
                now = [] if L == "MLB" and old else [[*x, 0, int(i in p["cut_all"])] for i, x in enumerate(p["g"]) if x[2] == opp]
                p["met"] = [x[:-1] for x in now + old if p["short"] or not x[-1]][:MEETINGS]
                script = game_script(L, p, g["home"] != p["t"], lines_of(g, odds["main"]), role.get(p["id"]))
                script = script + rest_script(L, p, *g["b2b"][::1 if g["home"] == p["t"] else -1])
                split = lost_with.get(ix[p["id"], p["k"]], [])
                tm = pt["found"].get((L, p["id"])) if p["k"] == "S" else None
                if split:
                    move = None if tm else teammate_move(L, p, split)
                    p["wo"] = [dict(n=names(P[k]["n"] for k in x["k"]), g=x["g"], og=x["og"], w=[round(v, 2) for v in x["w"]], o=x["o"] and [round(v, 2) for v in x["o"]], **({"on": 1} if move and move[1] is x else {})) for x in split]
                    if move and move[0]:
                        script = script + [[f"Teammate out {move[0]:+g}%", move[0], [c for c in cols["S"] if c != "pm"], f"{names(P[k]['n'] for k in move[1]['k'])} out: {move[1]['w'][0]:.1f} {VOLUME_WORD[L]} in {move[1]['g']} games without, counted at half weight and capped at 10%", 1]]
                show = script
                if tm:
                    p["tm"] = [round(tm[k], 2) if k in tm else None for k in ("t", "ev", "pp", "sh", "miss")] + [tm.get("src")]
                    script, show = minutes_script(L, p, script, tm, [P[k]["n"] for k in split[0]["k"]] if split else [])
                if show:
                    p["sc"] = show
                x = model_projection(L, E, p, g, p["t"], opp, script=script, tm=tm, rival=next((q for q in P if st and q["k"] == "G" and q["t"] == opp and clean(q["n"]) == clean(st[0])), None))
                p["x"] = [[round(v, 3) for v in x[k]] if x[k] else 0 for k in ("total", "base", "def", "env", "side", "h2h")]
                p["h"] = p["met"]
                p["met"] = x["met"]

        priced = lambda i, key: bool(steps.get((i, key)) or books.get((i, key)))

        def market_mean(i, key):
            """The average that agrees with the market's price nearest to even, when that price is not too lopsided to say much."""
            b = books.get((i, key)) or {}
            a = priced(i, key) and anchor({"pin": b.get("N"), "fd": b.get("F"), "k": [[l, *q] for l, q in sorted(steps.get((i, key), {}).items())]})
            return mean_at(a[0], a[1], phi[key]) if a and .1 < a[1] < .9 else None

        for i, p in enumerate(P):
            if p.get("x") and p["k"] in "SG":
                new = from_market(L, cols[p["k"]], p["x"][0], lambda key: market_mean(i, key) if key in MARKETS[L] and MARKETS[L][key][1] == p["k"] else None)
                if new:
                    p["mx"] = new

        def projection(i, key):
            """Ours, or for a prop without a price of its own the one built from the market's other prices."""
            p = P[i]
            return dot([MARKETS[L][key][2].get(c, 0) for c in cols[p["k"]]], p["mx"] if "mx" in p and not priced(i, key) else p["x"][0])

        def own_chance(i, key, m, line, M):
            """Our own chance of going over. Ice time has its own, from how far the formula missed in past games."""
            tm = P[i].get("tm")
            if key == "toi" and tm and tm[4]:
                return pt["over"]({"z": pt["misses"]}, tm[0], tm[4], line)
            return model_at(L, P[i], key, phi[key], m, line, M) if M else log_chance(m, spread(L, P[i], key, phi[key], m), line)

        board = {}
        for (i, key), rows in found.items():
            b, k = books[i, key].get("N") or books[i, key].get("F"), steps.get((i, key))
            board[i, key] = sort_board(rows, b[0] if b else min(k, key=lambda q: abs(k[q][0] - .5)) if k else projection(i, key))
        # A safety check on props rated from game logs. PrizePicks sets its lines near even, so if our chances for a prop lean
        # one way across the whole board, the stat is not counted the way we think. Those lines are shown but not flagged.
        fits = {}
        for key in OWN[L]:
            c = sorted(own_chance(i, key, m, x[0][0], None) for (i, k), x in board.items() if k == key and x[0] for m in [projection(i, key)])
            fits[key] = .47 <= c[len(c) // 2] <= .53 or key == "toi" and bool(pt["f"]) and .4 <= c[len(c) // 2] <= .6 if len(c) >= 4 else True
        for i, key in sorted(set(steps) | set(board) | set(books) | set(ladder)):
            p = P[i]
            g, opp = nxt[p["t"]]
            M = {"sport": L, "p": i, "stat": key, "game": g["id"], "k": [[a, *b] for a, b in sorted(steps.get((i, key), {}).items())], "pin": books[i, key].get("N"), "fd": books[i, key].get("F")}
            pp, low, high = board.get((i, key)) or (None, [], [])
            if pp:
                M["std"] = pp[0]
            main_lines = {(n, b[0]) for n, b in (("Pinnacle", M["pin"]), ("FanDuel", M["fd"])) if b}
            alt = sorted((q[:5] for q in ladder[i, key].values() if (q[4], q[0]) not in main_lines), key=lambda q: (q[0], q[4] != "Pinnacle"))
            if alt:
                M["alt"] = alt
            for name, b in (("Pinnacle", M["pin"]), ("FanDuel", M["fd"])):  # Kalshi against the sportsbook at the sportsbook's line
                k = b and fair_over({"k": M["k"]}, b[0], phi[key])
                if k and k[2]:
                    near = next((q for q in M["k"] if q[0] == b[0]), None)
                    M["gap"] = dict(v=round((k[0] - b[1]) * 100, 1), vs=name, line=b[0], k=round(k[0], 4), wide=bool(near and near[2] <= b[1] * 100 <= near[3]))
                    break
            # Movement: today's chance against the oldest one kept from the last 24 hours, at the same line
            tag = f"{L}|{p['id']}|{key}|{g['id']}"
            seen.add(tag)
            S1 = [x for x in snap.get(tag, []) if t_now - x[0] <= 1500]
            now_line = min(M["k"], key=lambda q: abs(q[1] - .5))[:2] if M["k"] else (M["fd"] or M["pin"] or [None])[:2]
            if S1:
                x = S1[0]
                then = next((q for q in S1 if q[1] is not None), None)
                now = fair_over({"k": M["k"]} if M["k"] else {"fd": M["fd"], "pin": M["pin"]}, then[1], phi[key]) if then else None
                first = next((q for q in S1 if q[3] is not None), None)
                M["mv"] = dict(h=round((t_now - x[0]) / 60, 1), d=round((now[0] - then[2]) * 100, 1) if now and now[2] else None, line=[first[3], pp[0]] if first and pp and first[3] != pp[0] else None)
            if not S1 or t_now - S1[-1][0] >= 175 or pp and S1[-1][3] != pp[0]:
                S1.append([t_now, *(now_line if len(now_line) == 2 else [None, None]), pp and pp[0]])
            snap[tag] = S1
            mkts.append(M)
            vec = [MARKETS[L][key][2].get(c, 0) for c in cols[p["k"]]]
            m = projection(i, key)
            give = {t: dot(vec, a[p["p"]]) for t, a in al.items() if p["p"] in a}
            rank = 1 + sum(v > give[opp] + 1e-9 for v in give.values()) if opp in give else None  # 1st gives up the most
            gone = state[i] == "out"
            st = starter(g, p["t"]) if L == "NHL" and p["k"] == "G" else None  # saves only count if this goalie starts
            net = None if L != "NHL" or p["k"] != "G" else "wait" if not st else "bench" if clean(st[0]) != clean(p["n"]) else "yes" if st[1].lower().startswith("confirm") else "wait"
            se = margin_of_error(L, p, key, phi[key], m)
            # Some PrizePicks lines can only be played one way. Goblins and demons nearly always are
            rows = [("PrizePicks", *pp, "S")] if pp else []
            if M["fd"]:
                rows.append(("FanDuel", M["fd"][0], M["fd"][4], None, None))
            if not rows and now_line[0] is not None and M["k"]:
                rows = [("Kalshi", now_line[0], None, None, None)]
            rows += [("PrizePicks", *x, k) for k, q in (("G", low), ("D", high)) for x in q]
            # One standard line for each prop goes to the results log. Goblins and demons are left out, because they win more or less often by design
            for app, line, at, only, tag in rows[:1] if not rows or rows[0][4] not in ("G", "D") else ():
                f = (fair_over(M, line, phi[key], skip=app) or [own_chance(i, key, m, line, M)])[0]
                if gone or net == "bench" or abs(f - .5) > (.15 if app == "Kalshi" else .25):
                    continue
                sp_rank = ((sp or {}).get("t", {}).get(key, {}).get(opp, {}).get(p["p"]) or [None, None])[1] if L == "NHL" else None  # the page ranks NHL skaters with Shot Propz's tables
                rated.append(dict(date=us_day(g["start"]), league=L, game_id=g["id"], player_id=p["id"], player_name=p["n"], team=p["t"], opponent=opp, prop_type=key, prop=MARKETS[L][key][0], line=line, line_from=app, spread=lines_of(g, odds["main"])[0], gtd=state[i] == "gtd", trim=bool(g.get("heavy")) and key in TRIM[L], m=len(mkts) - 1, p=i, player={"k": p["k"], "p": p["p"]}, f=None if L not in ("NBA", "NHL") or p["k"] != "S" else pt["f"] if p.get("tm") else 0,
                                  game_status="pre" if g["state"] == "pre" and when(g["start"]) > dt.datetime.now(dt.timezone.utc) else "live", over=f, low=m - se, high=m + se,
                                  rating=grade_ice(f) if key == "toi" and p.get("tm") else grade_over([dot(vec, x[4:]) for x in p["g"][:20]], [dot(vec, x[4:]) for x in p["h"]], line, sp_rank or rank, 32 if sp_rank else len(give))))
            for app, line, at, only, tag in rows:
                got = fair_over(M, line, phi[key], skip=app)
                if not got and app == "FanDuel":
                    continue  # nothing independent to compare its price with
                mine = own_chance(i, key, m, line, M)
                f, basis, sure = got or (mine, "our projection", False)
                side, c = ("Over", f) if (only == "O" if tag in ("G", "D") else f >= .5) else ("Under", 1 - f)
                row = dict(m=len(mkts) - 1, line=line, src=app, at=at, basis=basis, sure=sure, flag=None)
                if app == "FanDuel":  # the side with the better value at FanDuel's price
                    ev = [f / implied(M["fd"][2]) - 1, (1 - f) / implied(M["fd"][3]) - 1]
                    q = ev[1] > ev[0]
                    side, c = ("Under", 1 - f) if q else ("Over", f)
                    row.update(price=M["fd"][2 + q], ev=round(ev[q], 4))
                    if ev[q] >= .01 and sure and not gone:
                        row["flag"] = "value"
                elif tag in ("G", "D"):
                    # These pay less (goblin) or more (demon) than a standard pick, so the usual break-evens do not apply. pay is the share of
                    # a standard pick's payout at which this line does as well as a 54.34% standard pick
                    row.update(kind=tag, pay=round(FLEX / c, 2))
                    if not got:
                        row["own"] = "logs"
                    elif (sure or "one-sided" in basis) and not gone and c >= (.65 if tag == "G" else .42):
                        row["flag"] = "goblin" if tag == "G" else "demon"
                elif app == "PrizePicks" and c > .75:
                    row["odd"] = True  # standard lines are never this lopsided, so it is most likely a goblin, a demon or an old line
                elif sure and not gone and not (app == "Kalshi" and c > .65) and not (app == "PrizePicks" and only and only != side[0]):
                    # Without a PrizePicks line, only a Kalshi line close enough to even to be a standard PrizePicks line counts
                    row["flag"] = "power" if c >= POWER else "flex" if c >= FLEX else None
                elif app == "PrizePicks" and key in OWN[L] and not got and p["c"] >= (6 if L == "NFL" else 10):
                    row["own"] = "logs" if fits[key] else "check"
                    if fits[key] and not gone and not (only and only != side[0]):
                        row["flag"] = "power" if c >= POWER else "flex" if c >= FLEX else None
                row.update(side=side, chance=round(c, 4), odds=odds_of(c), proj=round(m, 1), se=round(se, 2), mine=round(mine if side == "Over" else 1 - mine, 4), rank=rank, of=len(give), l10=hit_rate(p, vec, line, side, 10), all=hit_rate(p, vec, line, side, 99))
                if net:
                    row["net"] = net
                    if net != "yes":
                        row["flag"] = None
                lines.append(row)
                if row["flag"]:
                    flags[row["flag"]].append(dict(sport=L, pick=f"{p['n']} {side} {line:g} {MARKETS[L][key][0]}", pay=row.get("pay"), chance=round(c, 4), ev=row.get("ev"), rank=rank, line_from=app if app != "Kalshi" else "Kalshi, check PrizePicks has it", chance_from="game logs" if row.get("own") else basis, game=g["id"]))
        # Two players added together, rated from both game logs. Anything else PrizePicks offers is listed without a rating.
        for x in [x for x in extras if x[0] == L and len(x) == 3]:
            _, at, (_, name, label, line, gid, only, key) = x
            extras.remove(x)
            here = next((q for q in games if q["id"] == gid), {})
            status = [i[0] or "" for i in (inj[L].get(clean(n)) for n in name.split(" + ")) if i and (not i[3] or i[3] in (S["teams"].get(here.get("home")), S["teams"].get(here.get("away"))))]
            if any(map(IS_OUT.search, status)):
                continue
            e = dict(sport=L, who=name, label=label, line=line, game=gid, at=at, only=only)
            if any(map(IS_GTD.search, status)):
                e["gtd"] = 1
            two = [find(n, MARKETS[L][key][1], gid) for n in name.split(" + ")] if key else []
            if len(two) == 2 and None not in two and not any(state[i] == "out" for i in two):
                ms = [projection(i, key) for i in two]
                f = log_chance(sum(ms), sum(spread(L, P[i], key, phi[key], m) for i, m in zip(two, ms)), line)
                side, c = ("Over", f) if f >= .5 else ("Under", 1 - f)
                flag = None if c > .75 or only and only != side[0] else "power" if c >= POWER else "flex" if c >= FLEX else None
                e.update(p=two, stat=key, side=side, chance=round(c, 4), odds=odds_of(c), proj=round(sum(ms), 1), flag=flag)
                if flag:
                    flags[flag].append(dict(sport=L, pick=f"{name} {side} {line:g} {MARKETS[L][key][0]}", chance=round(c, 4), ev=None, rank=None, line_from="PrizePicks", chance_from="game logs", game=gid))
            extras.append((L, at, None, e))
        missed[L] = {"names": sorted(lost["names"])[:40], "teams": sorted(lost["teams"])[:40], "props": [k for k, v in lost["props"].most_common(30) if v]}
        # Fantasy: a safe starter facing one of the ten or so teams that give up the most to the position
        level = {}
        pts = {i: dot(FANTASY[L][p["k"]], p["a"]) for i, p in enumerate(P)}
        for grp, n in STARTERS[L].items():
            v = sorted((pts[i] for i, p in enumerate(P) if group(L, p["p"]) == grp), reverse=True)
            if v:
                level[grp] = v[min(n, len(v)) - 1]
        for i, p in enumerate(P):
            w = FANTASY[L][p["k"]]
            if p["t"] not in nxt or p["p"] not in mean or state[i] == "out":
                continue
            g, opp = nxt[p["t"]]
            st = g.get(("home" if g["home"] == p["t"] else "away") + "Starter")
            if p["k"] == "G" and st and clean(st[0]) != clean(p["n"]) or opp not in al or p["p"] not in al[opp]:
                continue
            m = dot(w, matchup(L, p["l"], al[opp][p["p"]], mean[p["p"]]))
            rank = 1 + sum(dot(w, a[p["p"]]) > dot(w, al[opp][p["p"]]) + 1e-9 for a in al.values() if p["p"] in a)
            if m >= level.get(group(L, p["p"]), 1e9) and rank <= len(al) / 3:
                flags["smash"].append(dict(sport=L, p=i, name=p["n"], pos=p["p"], team=p["t"], opp=opp, points=round(m, 1), rank=rank, of=len(al), game=g["id"]))
    for x in props_to_log(rated, flags["smash"]):  # the same tiers on the board as in the results log: [tier, side, line, rating, where the line is from]
        if x["game_status"] == "pre" and x["tier"]:
            mkts[x["m"]].setdefault("tier", []).append([x["tier"], x["side"], x["line"], x["rating"], x["line_from"]])
    out = {L: missing(L, leagues[L]["p"], inj[L], leagues[L]["teams"]) for L in LEAGUE}
    for g in games:  # Kalshi against the sportsbook, both as the home team's chance
        mine = [w for w in wins if w["sport"] == g["sport"] and same_game(g, w["ev"])]
        k = {w["team"]: (w["bid"], w["ask"]) for w in mine if w.get("kind", "ml") == "ml"}
        code = KTEAM[g["sport"]].get(g["home"], g["home"])
        q = [k.get(KTEAM[g["sport"]].get(g[s], g[s])) for s in ("home", "away")]
        k = home_kalshi(g, mine)
        if any(q):  # [bid, ask] in cents for the home team, then the away team
            g["kalshi"] = q
        g["kal"] = {"spread": [], "total": []}  # [line, chance, bid, ask], as the home team covering and as the over
        if k:
            g["kal"]["ml"] = k
        for w in mine:
            if w.get("kind") in ("spread", "total") and w["ask"] - w["bid"] <= 10:
                if w["kind"] == "total" or w["team"] == code:
                    row = [w["line"] if w["kind"] == "total" else -w["line"], w["bid"], w["ask"]]
                else:
                    row = [w["line"], round(100 - w["ask"], 1), round(100 - w["bid"], 1)]
                g["kal"][w["kind"]].append([row[0], round((row[1] + row[2]) / 200, 4), *row[1:]])
        for kind in ("spread", "total"):
            g["kal"][kind].sort()
        x = odds["main"].get(g["sport"])
        if x and g["state"] == "pre" and (NOW - when(x["at"])).total_seconds() < 12 * 3600 and g["id"] in x["games"]:
            q = x["games"][g["id"]]
            g["pin"], g["fd"], g["odds_at"] = q.get("pinnacle"), q.get("fanduel"), x["at"]
        for book, o in (("Pinnacle", g.get("pin")), ("FanDuel", g.get("fd")), (g.get("book"), g.get("odds"))):  # the first one with a two-way price gives the fair chance
            if o and all(o["ml"]):
                g["fair"], g["fair_from"] = round(no_vig(*o["ml"]), 4), book
                break
        g["moves"] = [m for m in odds["parlay"].get(g["sport"], {}).get("moves", []) if m["game"] == g["id"]] if g["state"] == "pre" else []
        if g["state"] == "pre":
            grade_game(g, hist[g["sport"]], hist.get("splits", {}).get("games", {}).get(g["id"]), out[g["sport"]])
    for k in [k for k in snap if k not in seen]:
        del snap[k]
    days = sorted({r[0] for l in leagues.values() for p in l["p"] for r in p["g"][:20] + p.get("h", [])})
    at = {d: i for i, d in enumerate(days)}
    for L, l in leagues.items():
        for p in l["p"]:
            keep = 20 if L != "MLB" or "x" in p else 5
            p["g"], p["cut"] = [[at[r[0]]] + r[1:] for r in p["g"][:keep]], [i for i in p["cut"] if i < keep]
            p["h"] = [[at[x[0]]] + x[1:-1] for x in p.get("h", [])]
            for k in ("f", "kept", "cut_all", "short") + (() if p["h"] else ("h",)) + (() if p["cut"] else ("cut",)):
                del p[k]
    flags["power"].sort(key=lambda r: -r["chance"])
    flags["flex"].sort(key=lambda r: -r["chance"])
    flags["value"].sort(key=lambda r: -r["ev"])
    for k in ("goblin", "demon"):
        flags[k].sort(key=lambda r: -r["chance"])
    flags["smash"].sort(key=lambda r: -r["points"])
    markets = {L: {k: dict(label=m[0], kind=m[1], own=k in OWN[L], v=[m[2].get(c, 0) for c in COL[L][m[1]]], names=m[3]) for k, m in M.items()} for L, M in MARKETS.items()}
    return dict(v=4, missed=missed, splits_at=hist.get("splits", {}).get("at"), days=days, markets=markets, leagues=leagues, games=games, inj=inj, mkts=mkts, lines=lines, extras=[x[3] for x in extras], flags=flags, rated=rated, ice=pt["misses"], shotpropz=sp and {"at": sp["at"], "t": sp["t"]})


if __name__ == "__main__":
    main()
