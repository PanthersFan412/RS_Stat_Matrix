"""Playing-time formulas for the Sports Betting dashboard: NHL ice time and NBA minutes.

update_data.py calls run() on every update. Needs only Python, no pip installs. formulas.json.gz holds what was learned from four seasons
of games and each player's recent games up to the day it was made. Games after that day are read once and kept in history.json.

NHL: regular, power-play and penalty-kill minutes, each a share of the team's time, moved by who is dressed, tonight's lines and units,
recent form, rest and the odds. Lines come from Daily Faceoff. NBA: recent minutes, usual role, who is out, spread and rest.
If a page can't be read the last lines are used, then the last game's lineup, and if everything fails update_data.py keeps its old averages.
"""
import json, gzip, os, re, math, time, unicodedata, collections, statistics, bisect, html, urllib.request
import datetime as dt
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ESPN = "https://site.api.espn.com/apis/site/v2/sports/"
VERSION = 2          # written on every pick made with these formulas
SHRINK = .93         # posted lines are sometimes wrong, so an ice time chance is pulled slightly toward even
team = lambda t: {"UTAH": "UTA"}.get(t, t)
nz = lambda s: unicodedata.normalize("NFD", s or "").encode("ascii", "ignore").decode().lower().replace(".", "").replace("'", "").replace("-", " ").strip()
mean = lambda v: sum(v) / len(v)
gapdays = lambda a, b: (dt.date.fromisoformat(a) - dt.date.fromisoformat(b)).days
season_of = lambda day: int(day[:4]) + (int(day[5:7]) > 7)


def ew(v, h):
    """An average where a game counts half as much every h games back. Oldest first."""
    w = s = 0
    q, step = 1., .5 ** (1 / h)
    for x in reversed(v):
        w += q
        s += q * x
        q *= step
    return s / w


def web(url, raw=False, tries=2):
    for k in range(tries):
        try:
            r = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (sports-dashboard)"})
            with urllib.request.urlopen(r, timeout=20) as f:
                b = f.read()
            return b.decode("utf-8", "replace") if raw else json.loads(b)
        except Exception:
            if k + 1 == tries:
                raise
            time.sleep(2)


def names_to(ids, people):
    """{index in ids' names: pid}. people: {pid: name}. Same name first, then the last name when only one player fits."""
    full, last = {}, collections.defaultdict(list)
    for p, n in people.items():
        full[nz(n)] = p
        last[nz(n).split()[-1]].append((nz(n), p))
    out = []
    for n in ids:
        n = nz(n)
        p = full.get(n)
        if p is None and n:
            c = last.get(n.split()[-1], [])
            c = [x for x in c if x[0][0] == n[0]] or (c if len(c) == 1 else [])
            p = c[0][1] if len(c) == 1 else None
        out.append(p)
    return out


# ---------------------------------------------------------------- NHL
class Ice:
    """State of every skater and team before the next game. play() adds a finished game, features() describes a game about to start.
    A game: dict(id, day, T={team: dict(home, R=[[pid, name, is_d, toi, ev, pp, sh]], L={pid: [early mates, usual mates]}, pp1, pk1)})"""
    def __init__(self, st=None):
        st = st or {}
        self.h = st.get("h", {})        # pid: [[day, team, home, toi, ev share, pp share, sh share]], last 82
        self.ln = st.get("ln", {})      # pid: [mates' usual shares (20), on PP1 (10), on PK1 (10), mates (5)]
        self.t = st.get("t", {})        # team: [[pp, sh]] last 40
        self.last = st.get("last", {})  # team: day of its last game
        self.up = st.get("up", {})      # team: its last lineup, for when no lines are posted

    def dump(self):
        return dict(h=self.h, ln=self.ln, t=self.t, last=self.last, up=self.up)

    def one(self, pid, d, day, tm, home):
        """What the game logs say about one skater before this game."""
        s = season_of(day)
        h = [x for x in self.h.get(pid, []) if season_of(x[0]) >= s - 1][-82:]
        f = dict(pid=pid, F=0. if d else 1., n=len(h), ns=sum(season_of(x[0]) == s for x in h))
        if len(h) < 3:
            f.update(s_ev=.17 if not d else .27, l_ev=.17 if not d else .27, q_ev=.17 if not d else .27, s_pp=.04, l_pp=.04, q_pp=.04, s_sh=.05, l_sh=.05, q_sh=.05, toi6=mean([x[3] for x in h]) if h else 11. if not d else 15.)
            return f
        md = statistics.median(x[3] for x in h)
        c = [x for x in h if x[3] > .7 * md]
        t = [x[3] for x in c]
        for j, k in ((4, "ev"), (5, "pp"), (6, "sh")):
            v = [x[j] for x in c]
            f["s_" + k], f["l_" + k], f["q_" + k] = ew(v, 8), ew(v, 25), ew(v, 3)
        cs = [x[3] for x in c if season_of(x[0]) == s] or t
        base = .4 * mean(cs) + .4 * mean(cs[-10:]) + .2 * mean(cs[-5:])
        side = [x[3] for x in c if season_of(x[0]) == s and x[2] == home]
        f.update(toi6=ew(t, 6), toi3=ew(t, 2), toi25=ew(t, 25), site=.85 * base + .15 * (sum(side) + 6 * base) / (len(side) + 6),
                 sd=statistics.pstdev(cs[-20:]) if len(cs) > 4 else 2., lastrat=h[-1][3] / statistics.median(t), gap=min(30, gapdays(day, h[-1][0])), newteam=sum(x[1] != tm for x in h[-10:]) / len(h[-10:]))
        return f

    def team_rows(self, day, tm, opp, home, lineup, p, tot):
        """lineup: dict(R=[(pid, is_d)], L={pid: mates}, pp1=set, pk1=set). p: chance of winning. Returns {pid: features}."""
        P = {pid: self.one(pid, d, day, tm, home) for pid, d in lineup["R"]}
        seven = sum(f["F"] == 0 for f in P.values()) >= 7   # 11 forwards and 7 defensemen
        for d, want, per in ((0, 11 if seven else 12, 3), (1, 6, 2)):
            q = [f for f in P.values() if f["F"] != d]
            short = max(0, want - len(q)) if len(P) < 18 else 0   # somebody will be called in for a player who is out
            m = (sum(f["s_ev"] for f in q) + short * (.17 if not d else .27)) / per
            for i, f in enumerate(sorted(q, key=lambda f: -f["s_ev"])):
                f["nev"], f["rk"] = max(.5, m), i
        npp, nsh = sum(f["s_pp"] for f in P.values()) / 5, sum(f["s_sh"] for f in P.values()) / 4
        b2b = float(self.last.get(tm) is not None and gapdays(day, self.last[tm]) == 1)
        ob = float(self.last.get(opp) is not None and gapdays(day, self.last[opp]) == 1)
        th, oh = self.t.get(tm, [[4.8, 4.8]]), self.t.get(opp, [[4.8, 4.8]])
        out = {}
        for i, f in enumerate(sorted(P.values(), key=lambda f: -f["s_pp"])):
            pid = f["pid"]
            f.update(prk=i, npp=max(.5, npp), nsh=max(.5, nsh), tpp=mean([x[0] for x in th]), tsh=mean([x[1] for x in th]), opk=mean([x[1] for x in oh]), opp=mean([x[0] for x in oh]), p=p - .5, tot=tot, home=float(home), b2b=b2b, ob2b=ob)
            hm, hp, hk, hl = self.ln.get(pid, [[], [], [], []])
            js = [j for j in lineup["L"].get(pid, []) if j in P]
            m = mean([P[j]["s_ev"] for j in js]) if js else None
            have = m is not None and len(hm) >= 3
            f["dm"], f["d3"], f["d20"] = (100 * (m - mean(hm[-n:])) if have else 0. for n in (8, 3, 20))
            pu, ku = mean(hp) if hp else None, mean(hk) if hk else None
            u = float(pid in lineup["pp1"]) if lineup["pp1"] else pu if pu is not None else 0.
            k = float(pid in lineup["pk1"]) if lineup["pk1"] else ku if ku is not None else 0.
            f.update(u=u, du=u - pu if pu is not None else 0., k1=k, dk=k - ku if ku is not None else 0., same=mean([len(set(js) & set(a)) / len(js) for a in hl]) if js and hl else 0.,
                     mtoi=mean([P[j]["toi6"] for j in js]) if js else f["toi6"], mpp=mean([P[j]["s_pp"] for j in js]) if js else f["s_pp"], mate=m)
            out[pid] = f
        return out

    def play(self, g):
        add, now = [], {}
        for tm, x in g["T"].items():
            R = x["R"]
            if len(R) < 16:
                continue
            ev, pp, sh = sum(r[4] for r in R) / 5, sum(r[5] for r in R) / 5, sum(r[6] for r in R) / 4
            share = {r[0]: self.one(r[0], r[2], g["day"], tm, x["home"])["s_ev"] for r in R}
            for pid, name, d, toi, a, b, c in R:
                old = self.h.get(pid, [])
                add.append((pid, [g["day"], tm, x["home"], round(toi, 2), round(a / ev, 4), round(b / pp, 4) if pp > .5 else old[-1][5] if old else .05, round(c / sh, 4) if sh > .5 else old[-1][6] if old else .05]))
                full = [j for j in x["L"].get(pid, [[], []])[1] if j in share]
                v = self.ln.setdefault(pid, [[], [], [], []])
                if full:
                    now[pid] = (round(mean([share[j] for j in full]), 4), full)
            for pid, *_ in R:
                v = self.ln[pid]
                if pid in now:
                    v[0] = (v[0] + [now[pid][0]])[-20:]
                    v[3] = (v[3] + [now[pid][1]])[-5:]
                if x["pp1"]:
                    v[1] = (v[1] + [int(pid in x["pp1"])])[-10:]
                if x["pk1"]:
                    v[2] = (v[2] + [int(pid in x["pk1"])])[-10:]
            self.t[tm] = (self.t.get(tm, []) + [[round(pp, 2), round(sh, 2)]])[-40:]
            if not x["L"] and tm in self.up:   # no shift records: keep the lines of the game before
                self.up[tm] = dict(self.up[tm], day=g["day"], R=[[r[0], r[2], r[1]] for r in R])
                continue
            self.up[tm] = dict(day=g["day"], R=[[r[0], r[2], r[1]] for r in R], L={p: v[1] for p, v in x["L"].items()}, pp1=list(x["pp1"]), pk1=list(x["pk1"]))
        for pid, row in add:
            self.h[pid] = (self.h.get(pid, []) + [row])[-82:]
        for tm in g["T"]:
            self.last[tm] = g["day"]


def units(shifts, people):
    """Lines and units from shift records. shifts: {name: [(start, end)]} for both teams in one dict per team. Returns {team: (L, pp1, pk1)}."""
    out, M = {}, {}
    for tm, P in shifts.items():
        on = {}
        for n, v in P.items():
            s = bytearray(3600)
            for a, b in v:
                a, b = max(0, a), min(3600, b)
                if b > a:
                    s[a:b] = b"\1" * (b - a)
            tot = sum(s)
            if tot < 2200 and not (len(v) <= 4 and tot > 500):   # not a goalie
                on[n] = s
        M[tm] = on, [sum(x) for x in zip(*on.values())] if on else [0] * 3600
    for tm in M:
        on, c = M[tm]
        co = M[next(t for t in M if t != tm)][1]
        pid = dict(zip(on, names_to(list(on), {p: n for p, (n, d) in people[tm].items()})))
        ev = [i for i in range(3600) if c[i] == 5 == co[i]]
        pp, pk = next((i for i in range(3600) if c[i] == 5 and co[i] == 4), None), next((i for i in range(3600) if c[i] == 4 and co[i] == 5), None)
        S = {pid[n]: {i for i in ev if s[i]} for n, s in on.items() if pid[n]}
        L = {}
        for a in S:
            d = people[tm][a][1]
            m = [b for b in S if b != a and people[tm][b][1] == d]
            k = 1 if d else 2
            early = {i for i in S[a] if i < 900}
            first = sorted(((len(early & S[b]), b) for b in m), reverse=True)[:k]
            whole = sorted(((len(S[a] & S[b]), b) for b in m), reverse=True)[:k]
            L[a] = [[b for q, b in first if q > 20], [b for q, b in whole if q > 20]]
        def unit(at, size, n):
            if at is None:
                return []
            w = sorted(((sum(s[at:at + size]), pid[q]) for q, s in on.items() if pid[q]), reverse=True)[:n]
            return [p for q, p in w if q > 10]
        out[tm] = L, unit(pp, 45, 5), unit(pk, 40, 4)
    return out


def box_nhl(j, day):
    """One finished game from ESPN's box score, without lines."""
    c = j["header"]["competitions"][0]
    T = {x["team"]["id"]: [team(x["team"]["abbreviation"]), x["homeAway"] == "home"] for x in c["competitors"]}
    mm = lambda s: int(s.split(":")[0]) + int(s.split(":")[1]) / 60 if s and ":" in s else 0.
    out = {}
    for t in j["boxscore"].get("players", []):
        tm, home = T[t["team"]["id"]]
        R = []
        for s in t["statistics"]:
            k = s.get("names") or s.get("keys") or []
            for a in s.get("athletes", []):
                v = dict(zip(k, a.get("stats") or []))
                pos = ((a["athlete"].get("position")) or {}).get("abbreviation")
                if v and pos != "G" and mm(v.get("timeOnIce")):
                    R.append([a["athlete"]["id"], a["athlete"]["displayName"], int(pos == "D"), *(round(mm(v.get(q)), 3) for q in ("timeOnIce", "evenStrengthTimeOnIce", "powerPlayTimeOnIce", "shortHandedTimeOnIce"))])
        out[tm] = dict(home=int(home), R=R, L={}, pp1=[], pk1=[])
    return dict(day=day, T=out)


NHL_AB = {"TBL": "TB", "LAK": "LA", "NJD": "NJ", "SJS": "SJ", "UTAH": "UTA"}


def shift_rows(gid, home, away, web=web):
    """{team: {player name: [(start, end)]}} in seconds of regulation, from the NHL's shift feed, or its printed report when the feed is empty."""
    sec = lambda s: int(s.split(":")[0]) * 60 + int(s.split(":")[1])
    S = {home: collections.defaultdict(list), away: collections.defaultdict(list)}
    try:
        for x in web(f"https://api.nhle.com/stats/rest/en/shiftcharts?cayenneExp=gameId={gid}")["data"]:
            if x.get("duration") and x["typeCode"] == 517 and x["period"] <= 3:
                o = (x["period"] - 1) * 1200
                S[NHL_AB.get(x["teamAbbrev"], x["teamAbbrev"])][x["firstName"] + " " + x["lastName"]].append((o + sec(x["startTime"]), o + sec(x["endTime"])))
    except Exception:
        pass
    if not all(len(v) >= 18 for v in S.values()):
        y = int(str(gid)[:4])
        for c, t in (("TH", home), ("TV", away)):
            S[t] = collections.defaultdict(list)
            for b in re.split(r'class="playerHeading', web(f"https://www.nhl.com/scores/htmlreports/{y}{y + 1}/{c}{str(gid)[4:]}.HTM", raw=True))[1:]:
                n = re.match(r"[^>]*>\s*(\d+)\s+([^<,]+),\s*([^<]+)<", b)
                if n:
                    z = re.sub(r"[\s|]*\|[\s|]*", "|", html.unescape(re.sub(r"<[^>]+>", "|", b)))
                    for p, q, r in re.findall(r"\|\d+\|(\d)\|(\d+:\d\d) / \d+:\d\d\|(\d+:\d\d) / \d+:\d\d\|\d\d:\d\d", z):
                        if int(p) <= 3:
                            S[t][html.unescape(n.group(3).strip() + " " + n.group(2).strip()).title()].append(((int(p) - 1) * 1200 + sec(q), (int(p) - 1) * 1200 + sec(r)))
    return S


def add_lines(g, S):
    people = {tm: {r[0]: (r[1], r[2]) for r in x["R"]} for tm, x in g["T"].items()}
    for tm, (L, pp, pk) in units(S, people).items():
        g["T"][tm].update(L=L, pp1=pp, pk1=pk)
    return g


# ---------------------------------------------------------------- NBA
class Mins:
    """The same idea for NBA minutes. A game: dict(id, day, ot, margin for the home team, T={team: dict(home, R=[[pid, name, big, starter, minutes, fouls, benched]])})"""
    def __init__(self, st=None):
        st = st or {}
        self.h = st.get("h", {})        # pid: [[day, team, home, minutes, starter, fouls]], last 82
        self.z = st.get("z", {})        # pid: [[day, team, regulation minutes, zero when on the bench]], last 15
        self.r = st.get("r", {})        # team: {pid: [usual minutes, starter, big, day]}
        self.e = st.get("e", {})        # team: rating
        self.s = st.get("s", 0)
        self.last = st.get("last", {})

    def dump(self):
        return dict(h=self.h, z=self.z, r=self.r, e=self.e, s=self.s, last=self.last)

    def usual(self, pid, day, tm):
        v = [x[2] for x in self.z.get(pid, []) if x[1] == tm and season_of(x[0]) == season_of(day)]
        return ew(v, 5) if v else 0.

    def edge(self, home, away):
        return self.e.get(home, 0) - self.e.get(away, 0) + 2.2

    def team_rows(self, day, tm, opp, home, avail, spread, tot):
        """avail: [(pid, big)] of everyone who may play. spread: minus when this team is favored, None when there is none yet."""
        s, P = season_of(day), {}
        em = -self.edge(tm, opp) if home else self.edge(opp, tm)
        sp = em if spread is None else spread
        ez = {p: self.usual(p, day, tm) for p, _ in avail}
        cur = set(ez)
        gone = [x for p, x in self.r.get(tm, {}).items() if p not in cur and gapdays(day, x[3]) <= 12]
        total, big = sum(ez.values()), sum(ez[p] for p, b in avail if b)
        rank = {p: i for i, p in enumerate(sorted(ez, key=lambda p: -ez[p]))}
        H = {p: [x for x in self.h.get(p, []) if season_of(x[0]) >= s - 1][-82:] for p, _ in avail}
        sr = {p: ew([float(x[4]) for x in h], 5) if h else 0. for p, h in H.items()}
        srank = {p: i for i, p in enumerate(sorted(ez, key=lambda p: (-round(sr[p], 2), -ez[p])))}
        gap = lambda t: gapdays(day, self.last[t]) if t in self.last else 5
        for p, b in avail:
            h = H[p]
            sh = [x for x in h if season_of(x[0]) == s]
            if len(h) < 10 or len(sh) < 5:
                continue
            md = statistics.median(x[3] for x in h[-20:])
            c = [x for x in h if x[3] > .5 * md] or h
            m = [x[3] for x in c]
            cs = [x[3] for x in c if season_of(x[0]) == s] or m
            base = .4 * mean(cs) + .4 * mean(cs[-10:]) + .2 * mean(cs[-5:])
            ha = [x[3] for x in c if season_of(x[0]) == s and x[2] == home]
            on, off = [x[3] for x in c if x[4]], [x[3] for x in c if not x[4]]
            P[p] = dict(pid=p, site=.85 * base + .15 * (sum(ha) + 6 * base) / (len(ha) + 6), e3=ew(m, 2.5), e8=ew(m, 8), e25=ew(m, 25), last=h[-1][3], lastc=m[-1], sd=statistics.pstdev(m[-20:]) if len(m) > 3 else 5., sr=sr[p], srank=srank[p],
                        ez=ez[p], rank=rank[p], big=float(b), gap=min(30, gapdays(day, h[-1][0])), ng=len(sh), pf=sum(x[5] for x in h[-20:]) / max(1, sum(x[3] for x in h[-20:])), new=sum(x[1] != tm for x in h[-10:]) / 10, home=float(home),
                        up=(mean(on) if len(on) >= 3 else ew(m, 8)) - ew(m, 8), down=(mean(off) if len(off) >= 3 else ew(m, 8)) - ew(m, 8), tot=total, tb=big, miss=sum(x[0] for x in gone), mst=sum(x[1] for x in gone), mb=sum(x[0] * x[2] for x in gone),
                        fill=ew(m, 8) * (240 / max(total, 150) - 1), sp=sp, asp=abs(sp), aspr=abs(sp) * (ew(m, 8) - 20), ou=tot or 228., b2b=float(gap(tm) == 1), ob2b=float(gap(opp) == 1), em=em)
        return P

    def play(self, g):
        s = season_of(g["day"])
        if s != self.s:
            self.s, self.e = s, {t: v * .5 for t, v in self.e.items()}
        home, away = next(t for t, x in g["T"].items() if x["home"]), next(t for t, x in g["T"].items() if not x["home"])
        e = max(-20, min(20, g["margin"])) - self.edge(home, away)
        self.e[home], self.e[away] = self.e.get(home, 0) + .06 * e, self.e.get(away, 0) - .06 * e
        for tm, x in g["T"].items():
            r = self.r.setdefault(tm, {})
            for pid, name, big, st, mn, pf, cd in x["R"]:
                if mn or cd:
                    self.z[pid] = (self.z.get(pid, []) + [[g["day"], tm, round(mn / (1 + 5 * g["ot"] / 48), 1)]])[-15:]
                if mn:
                    self.h[pid] = (self.h.get(pid, []) + [[g["day"], tm, x["home"], mn, st, pf]])[-82:]
                    r[pid] = [round(self.usual(pid, g["day"], tm), 2), st, big, g["day"]]
            for p in [p for p, v in r.items() if gapdays(g["day"], v[3]) > 30]:
                del r[p]
            self.last[tm] = g["day"]


def box_nba(j, day):
    c = j["header"]["competitions"][0]
    T = {x["team"]["id"]: x for x in c["competitors"]}
    score = {x["homeAway"]: int(x["score"]) for x in c["competitors"]}
    out = {}
    for t in j["boxscore"].get("players", []):
        x, R = T[t["team"]["id"]], []
        for s in t["statistics"]:
            for a in s.get("athletes", []):
                v = dict(zip(s["keys"], a.get("stats") or [])) if not a.get("didNotPlay") else {}
                num = lambda q: float(v[q]) if str(v.get(q, "")).replace(".", "").isdigit() else 0.
                mn = num("minutes")
                R.append([a["athlete"]["id"], a["athlete"]["displayName"], int(((a["athlete"].get("position")) or {}).get("abbreviation") in ("C", "F", "PF")), int(bool(a.get("starter"))), mn, num("fouls"), int(not mn and "COACH" in (a.get("reason") or ""))])
        out[x["team"]["abbreviation"]] = dict(home=int(x["homeAway"] == "home"), R=R)
    return dict(day=day, ot=max((len(x.get("linescores", [])) for x in T.values()), default=4) - 4, margin=score["home"] - score["away"], T=out)


# ---------------------------------------------------------------- the learned part
def grow(trees, x):
    """Sum of decision trees. A tree is a list of [feature, threshold, left, right], where a whole number is the next node and a decimal is the answer."""
    s = 0.
    for t in trees:
        n = t[0]
        while isinstance(n, list):
            n = n[2] if x[n[0]] <= n[1] else n[3]
            n = t[n] if type(n) is int else n
        s += n
    return s


dotp = lambda w, x: sum(a * b for a, b in zip(w, x))


def ice_columns(f):
    """The inputs of the share formulas and of the last step, from one skater's features."""
    F, ln = f["F"], (math.log(f["nev"]), math.log(f["npp"]), math.log(f["nsh"]))
    def part(k, n):
        a = [f["s_" + k], f["l_" + k], f["q_" + k]]
        return [1., F] + a + [x * n for x in a] + [n]
    D = 1 - F
    ev = part("ev", ln[0]) + [f["dm"] * F, f["dm"] * D, f["d3"] * F, f["d3"] * D, f["d20"] * F, f["d20"] * D, F * f["s_ev"], f["same"] * f["dm"]]
    pp = part("pp", ln[1]) + [f["u"], f["du"], f["u"] * F, f["du"] * F, f["u"] * f["s_pp"]]
    sh = part("sh", ln[2]) + [f["k1"], f["dk"], f["k1"] * F, f["dk"] * F, f["k1"] * f["s_sh"]]
    return ev, pp, sh, [1., f["tpp"], f["opk"], f["p"], f["home"], f["tot"]], [1., f["tsh"], f["opp"], f["p"], f["home"], f["tot"]]


def ice_last(f, a, b, c, P, S):
    F, t6 = f["F"], f["toi6"]
    up, down = (t6 - 15) * F, (t6 - 19) * (1 - F)
    lin = [1., a, b, c, f["b2b"], f["b2b"] * up, f["ob2b"], f["p"] * up, f["p"] * down, f["lastrat"], min(f["gap"], 15), f["newteam"], f["home"]]
    rest = [f[k] for k in ("s_ev", "l_ev", "q_ev", "nev", "npp", "nsh", "s_pp", "s_sh", "toi6", "toi3", "toi25", "site", "dm", "d3", "d20", "u", "du", "k1", "dk", "same", "mtoi", "mpp", "F", "rk", "prk", "p")] + [abs(f["p"])] + [f[k] for k in ("tot", "home", "b2b", "ob2b", "lastrat", "gap", "newteam", "ns", "tpp", "opk")] + [P, S, f["sd"]]
    return lin, rest


def ice_predict(M, f):
    """Projected [total, regular, power-play, penalty-kill] minutes and the typical miss."""
    ev, pp, sh, tp, ts = ice_columns(f)
    P, S = dotp(M["pp_team"], tp), dotp(M["sh_team"], ts)
    V = dotp(M["ev_team"], [1., P, S, f["p"], abs(f["p"]), f["tot"]])
    a, b, c = max(0., dotp(M["ev"], ev) * V), max(0., dotp(M["pp"], pp) * P), max(0., dotp(M["sh"], sh) * S)
    lin, rest = ice_last(f, a, b, c, P, S)
    q = dotp(M["lin"], lin)
    x = [a, b, c, q] + rest
    return max(1., q + grow(M["trees"], x)), a, b, c, max(.8, grow(M["miss"], x))


MIN_COLS = ("site", "e3", "e8", "e25", "last", "lastc", "sd", "sr", "srank", "ez", "rank", "big", "gap", "ng", "pf", "new", "home", "up", "down", "tot", "tb", "miss", "mst", "mb", "fill", "sp", "asp", "aspr", "ou", "b2b", "ob2b", "em")


def min_predict(M, f):
    return max(1., f["site"] + grow(M["trees"], [f[k] for k in MIN_COLS]))


def over(M, m, sc, line):
    """Chance of more ice time than the line, from how far past projections missed."""
    z = M["z"]
    p = 1 - (bisect.bisect_right(z, (line - m) / sc) + .5) / (len(z) + 1)
    p = min(.985, max(.015, p))
    return 1 / (1 + math.exp(-SHRINK * math.log(p / (1 - p))))


# ---------------------------------------------------------------- every update
class Calls:
    """Free pages, a few at a time. After four failures in a row the rest are left for the next update, so a site that is down can't hold this one up."""
    def __init__(self):
        self.bad = 0

    def __call__(self, url, raw=False):
        if self.bad >= 4:
            raise OSError("skipped after four failures")
        try:
            r = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (sports-dashboard)"})
            with urllib.request.urlopen(r, timeout=12) as f:
                b = f.read().decode("utf-8", "replace")
            self.bad = 0
            return b if raw else json.loads(b)
        except Exception:
            self.bad += 1
            raise


def new_games(L, form, until, now):
    """Reads the finished regular-season games that are not saved yet. Returns how many were new."""
    path, box = ("hockey/nhl", box_nhl) if L == "NHL" else ("basketball/nba", box_nba)
    have, call = form.setdefault(L, {}), Calls()
    for i in [i for i, g in have.items() if g["day"] <= until]:
        del have[i]                                        # the newer formulas.json.gz already has them
    first = max([until] + [(dt.date.fromisoformat(max(g["day"] for g in have.values())) - dt.timedelta(3)).isoformat()] if have else [until])
    days, x = [], dt.date.fromisoformat(first) + dt.timedelta(1)
    while x <= now.date():
        days.append(x.isoformat())
        x += dt.timedelta(1)
    todo = []
    with ThreadPoolExecutor(6) as ex:
        for d, j in zip(days, ex.map(lambda d: call(f"{ESPN}{path}/scoreboard?dates={d.replace('-', '')}&limit=100"), days)):
            todo += [(d, e["id"]) for e in j.get("events", []) if e["status"]["type"]["completed"] and e["season"]["type"] == 2 and e["id"] not in have]

        def read(x):
            try:
                g = box(call(f"{ESPN}{path}/summary?event={x[1]}"), x[0])
                return g if len(g["T"]) == 2 and min(len(t["R"]) for t in g["T"].values()) >= 8 and not {"EAST", "WEST"} & set(g["T"]) else None
            except Exception:
                return None
        n = 0
        for (d, i), g in zip(todo, ex.map(read, todo)):
            if g:
                have[i], n = g, n + 1
        if L == "NHL":  # who played with whom, from the league's shift records. Tried again for a day when they are late
            late = [g for g in have.values() if not any(x["L"] for x in g["T"].values()) and g.get("tries", 0) < 8]
            ids = {}
            for d in {g["day"] for g in late}:
                try:
                    for x in call(f"https://api-web.nhle.com/v1/score/{d}")["games"]:
                        ids[d, NHL_AB.get(x["homeTeam"]["abbrev"], x["homeTeam"]["abbrev"])] = x["id"]
                except Exception:
                    pass

            def lines(g):
                g["tries"] = g.get("tries", 0) + 1
                home, away = next(t for t, x in g["T"].items() if x["home"]), next(t for t, x in g["T"].items() if not x["home"])
                try:
                    add_lines(g, shift_rows(ids[g["day"], home], home, away, call))
                    g.pop("tries")
                except Exception:
                    pass
            list(ex.map(lines, late))
    return n


def posted_lines(form, want, now):
    """Daily Faceoff's page for each team with a game coming up. want: {team: (full name, hours to its game)}. Read again after 10 minutes in the last two hours,
    after 25 minutes on game day, else after an hour. A page that can't be read keeps its last copy. Returns the teams read and the ones that failed."""
    old, call = form.setdefault("lines", {}), Calls()
    age = lambda t: (now - dt.datetime.fromisoformat(old[t]["at"])).total_seconds() / 60 if t in old else 1e9
    todo = [t for t, (n, h) in sorted(want.items(), key=lambda x: x[1][1]) if age(t) > (9 if h <= 2 else 24 if h <= 8 else 59)]

    def read(t):
        try:
            slug = re.sub("[^a-z]+", "-", nz(want[t][0])).strip("-")
            j = json.loads(re.search(r'__NEXT_DATA__"[^>]*>(.*?)</script>', call(f"https://www.dailyfaceoff.com/teams/{slug}/line-combinations", raw=True), re.S).group(1))["props"]["pageProps"]["combinations"]
            g = collections.defaultdict(list)
            for p in j["players"]:
                if re.fullmatch("f[1-4]|d[1-4]|pp1|pk1", p["groupIdentifier"] or ""):
                    g[p["groupIdentifier"]].append(p["name"])
            if sum(len(v) for k, v in g.items() if k[0] == "f") < 9 or sum(len(v) for k, v in g.items() if k[0] == "d") < 4:
                return None
            return dict(at=now.isoformat(), up=j["updatedAt"], by=j.get("sourceName"), g=g)
        except Exception:
            return None
    bad = []
    with ThreadPoolExecutor(6) as ex:
        for t, x in zip(todo, ex.map(read, todo)):
            if x:
                old[t] = x
            else:
                bad.append(t)
    return [t for t in todo if t not in bad], bad


us_day = lambda s: (dt.datetime.fromisoformat(s.replace("Z", "+00:00")) - dt.timedelta(hours=6)).date().isoformat()


def lineup_of(I, form, tm, squad, out):
    """Tonight's lineup for Ice.team_rows, without the players who are out, and where it is from."""
    x, last = form["lines"].get(tm), I.up.get(tm)
    if x and us_day(x["up"]) > I.last.get(tm, ""):        # posted after the team's last game
        full = sum(len(v) for k, v in x["g"].items() if k[0] == "f") >= 12   # then a seventh defenseman is only an extra
        names = [(n, k) for k, v in x["g"].items() if k[0] in "fd" and not (k == "d4" and full) for n in v]
        people = {**({r[0]: r[2] for r in last["R"]} if last else {}), **squad}
        pid = {n: p or "x" + n for (n, _), p in zip(names, names_to([n for n, _ in names], people))}
        R, L = [], {}
        for k in {k for _, k in names}:
            v = [pid[n] for n in x["g"][k]]
            for p in v:
                if p not in out and p not in L:
                    R.append((p, int(k[0] == "d")))
                    L[p] = [q for q in v if q != p and q not in out]
        unit = lambda k: {p for p in names_to(x["g"].get(k, []), people) if p} - out
        if len(R) >= 15:
            return dict(R=R, L=L, pp1=unit("pp1"), pk1=unit("pk1")), ["Daily Faceoff", x["up"], x["by"]]
    if not last:
        return None, None
    return dict(R=[(r[0], r[1]) for r in last["R"] if r[0] not in out and (r[0] in squad or not squad)], L={p: [q for q in v if q not in out] for p, v in last["L"].items()},
                pp1=set(last["pp1"]) - out, pk1=set(last["pk1"]) - out), ["last game", last["day"], None]


def run(hist, games, now):
    """games: [dict(sport, id, home, away, homeName, awayName, start, state, spread, total, p, squad={team: {pid: name}}, out={pid}, big={pid}, now: the next game of these teams)].
    Returns ({(league, pid): dict(t=minutes, pp, ev, sh, miss, src)}, [status notes], the spread of past misses)."""
    with gzip.open(os.path.join(HERE, "formulas.json.gz"), "rt", encoding="utf-8") as f:
        M = json.load(f)
    form, out, notes = hist.setdefault("form", {}), {}, []
    for L, kind, cls in (("NHL", "nhl", Ice), ("NBA", "nba", Mins)):
        todo = [g for g in games if g["sport"] == L and g["now"]]
        if not todo:
            continue
        said, ok = [], True
        try:
            n = new_games(L, form, M["until"], now)
            said.append(f"{n} new games")
        except Exception as e:  # the games saved so far still work
            ok = False
            said.append(f"new games could not be read ({type(e).__name__})")
        try:
            S = cls(M[kind]["seed"])
            for i, g in sorted(form.get(L, {}).items(), key=lambda x: (x[1]["day"], x[0])):
                S.play(g)
            for g in games:  # a game going on now is not in the logs yet, but it does mean two nights in a row
                if g["sport"] == L and g["state"] != "pre":
                    for t in (g["home"], g["away"]):
                        S.last[t] = max(S.last.get(t, ""), us_day(g["start"]))
            if L == "NHL":
                got, bad = posted_lines(form, {t: (g[s + "Name"], (dt.datetime.fromisoformat(g["start"].replace("Z", "+00:00")) - now).total_seconds() / 3600) for g in todo for s in ("home", "away") for t in [g[s]] if t in g["now"]}, now)
                if bad:
                    ok = False
                    said.append(f"Daily Faceoff could not be read for {', '.join(bad[:6])}{' and more' if len(bad) > 6 else ''}, so their last known lines are used")
            m, old = M[kind]["model"], []
            for g in todo:
                day = us_day(g["start"])
                for t, o, home in ((g["home"], g["away"], 1), (g["away"], g["home"], 0)):
                    if t not in g["now"]:
                        continue
                    squad = g["squad"].get(t, {})
                    if L == "NHL":
                        line, src = lineup_of(S, form, t, squad, g["out"])
                        if not line or len(line["R"]) < 12:
                            continue
                        if src[0] == "last game":
                            old.append(t)
                        for p, f in S.team_rows(day, t, o, home, line, .5 if g["p"] is None else g["p"] if home else 1 - g["p"], g["total"] or 6.).items():
                            if f["n"] >= 10 and f["ns"] >= 5:
                                v = ice_predict(m, f)
                                out[L, p] = dict(t=v[0], ev=v[1], pp=v[2], sh=v[3], miss=v[4], src=src)
                    else:
                        sp = None if g["spread"] is None else g["spread"] if home else -g["spread"]
                        for p, f in S.team_rows(day, t, o, home, [(p, int(p in g["big"])) for p in squad if p not in g["out"]], sp, g["total"]).items():
                            out[L, p] = dict(t=min_predict(m, f))
            k = sum(x[0] == L for x in out)
            said.append(f"{k} players projected" + (f", with the last game's lines for {', '.join(old[:8])}{' and more' if len(old) > 8 else ''}" if old else ""))
            ok = ok and k > 0
        except Exception as e:
            ok = False
            for x in [x for x in out if x[0] == L]:
                del out[x]
            said.append(f"{type(e).__name__}: {e}. Using the old averages")
        notes.append((f"{'NHL ice time' if L == 'NHL' else 'NBA minutes'} formula", ok, ", ".join(said)))
    return out, notes, M["nhl"]["model"]["z"]
