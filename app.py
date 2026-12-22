"""Bet Code Analyzer - single file. Monte Carlo match simulator + daily picks.
Run:  uvicorn app:app --host 0.0.0.0 --port 8000
"""
import asyncio, datetime as dt, difflib, os, re, time
from typing import Optional

import httpx
import numpy as np
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

app = FastAPI(title="Bet Code Analyzer")

# =====================================================================
# 1. BOOKING CODE LOADERS
# =====================================================================
UA = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}

# Verify in browser DevTools > Network after loading a code on bet9ja.com,
# then set this as an environment variable. {code} is replaced by the code.
BET9JA_URL = os.getenv(
    "BET9JA_URL",
    "https://sports.bet9ja.com/desktop/feapi/PlaceBetAuthAsync/GetBookedBet?BOOKCODE={code}",
)


def _ev(home, away, sport="", league="", kickoff=None, market="", outcome="", spec="", odds=None):
    return dict(home=home, away=away, sport=sport, league=league, kickoff=kickoff,
                market=market, outcome=outcome, spec=spec or "", odds=odds)


async def load_sportybet(code: str, country: str = "ng"):
    url = f"https://www.sportybet.com/api/{country}/orders/share/{code.strip()}"
    async with httpx.AsyncClient(timeout=20, headers=UA) as c:
        r = await c.get(url)
        r.raise_for_status()
        j = r.json()
    if j.get("bizCode") != 10000:
        raise ValueError(f"SportyBet: {j.get('message', 'code not found / expired')}")
    events = []
    for o in (j.get("data") or {}).get("outcomes", []):
        sport = o.get("sport") or {}
        cat = sport.get("category") or {}
        tour = cat.get("tournament") or {}
        mk = (o.get("markets") or [{}])[0]
        oc = (mk.get("outcomes") or [{}])[0]
        try:
            odds = float(oc.get("odds"))
        except (TypeError, ValueError):
            odds = None
        events.append(_ev(o.get("homeTeamName", ""), o.get("awayTeamName", ""),
                          sport.get("name", ""), f"{cat.get('name', '')} {tour.get('name', '')}".strip(),
                          o.get("estimateStartTime"), mk.get("desc", ""), oc.get("desc", ""),
                          mk.get("specifier", ""), odds))
    if not events:
        raise ValueError("No matches found in that code.")
    return events


def _walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


async def load_bet9ja(code: str):
    """Best-effort: finds anything that looks like 'Team A - Team B' in the response."""
    async with httpx.AsyncClient(timeout=20, headers=UA) as c:
        r = await c.get(BET9JA_URL.format(code=code.strip()))
        r.raise_for_status()
        j = r.json()
    events, seen = [], set()
    for d in _walk(j):
        for k in ("EVENTNAME", "eventName", "name", "DS", "EN"):
            v = d.get(k)
            if isinstance(v, str) and re.search(r"\s(-|vs\.?|v)\s", v, re.I):
                h, a = re.split(r"\s(?:-|vs\.?|v)\s", v, maxsplit=1, flags=re.I)
                if (h, a) in seen:
                    continue
                seen.add((h, a))
                market = str(d.get("MARKETNAME") or d.get("marketName") or d.get("MN") or "")
                outcome = str(d.get("OUTCOME") or d.get("outcomeName") or d.get("SELECTION") or d.get("ON") or "")
                try:
                    odds = float(d.get("ODDS") or d.get("odds") or d.get("O"))
                except (TypeError, ValueError):
                    odds = None
                events.append(_ev(h.strip(), a.strip(), str(d.get("SPORT") or "soccer"),
                                  str(d.get("LEAGUE") or ""), None, market, outcome, "", odds))
                break
    if not events:
        raise ValueError("Couldn't parse Bet9ja response - the endpoint probably needs updating.")
    return events


def parse_manual(text: str):
    """Lines: Home vs Away | market | outcome | odds | sport(optional)"""
    events = []
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = [p.strip() for p in line.split("|")]
        teams = re.split(r"\s(?:vs\.?|v|-)\s", parts[0], maxsplit=1, flags=re.I)
        if len(teams) != 2:
            continue
        market = parts[1] if len(parts) > 1 else ""
        outcome = parts[2] if len(parts) > 2 else ""
        try:
            odds = float(parts[3]) if len(parts) > 3 else None
        except ValueError:
            odds = None
        sport = parts[4] if len(parts) > 4 else "football"
        events.append(_ev(teams[0], teams[1], sport, "", None, market, outcome, "", odds))
    if not events:
        raise ValueError("Nothing parsed from manual text.")
    return events


# =====================================================================
# 2. TEAM STATS (TheSportsDB - free key "3"; set TSDB_KEY for premium)
# =====================================================================
KEY = os.getenv("TSDB_KEY", "3")
BASE = f"https://www.thesportsdb.com/api/v1/json/{KEY}"
_cache: dict = {}
TTL = 3600
_http_sem = asyncio.Semaphore(3)

SPORT_ALIASES = {"football": "soccer", "soccer": "soccer", "basketball": "basketball",
                 "ice hockey": "ice hockey", "hockey": "ice hockey", "baseball": "baseball",
                 "american football": "american football", "tennis": "tennis"}

TEAM_ALIASES = {"man utd": "Manchester United", "man united": "Manchester United",
                "man city": "Manchester City", "spurs": "Tottenham Hotspur",
                "tottenham": "Tottenham Hotspur", "wolves": "Wolverhampton Wanderers",
                "newcastle": "Newcastle United", "west ham": "West Ham United",
                "brighton": "Brighton and Hove Albion", "leicester": "Leicester City",
                "inter": "Inter Milan", "atl madrid": "Atletico Madrid", "atletico": "Atletico Madrid",
                "bayern": "Bayern Munich", "psg": "Paris Saint-Germain", "dortmund": "Borussia Dortmund",
                "leverkusen": "Bayer Leverkusen", "real sociedad": "Real Sociedad",
                "la lakers": "Los Angeles Lakers", "la clippers": "Los Angeles Clippers"}


def norm_sport(s: str) -> str:
    s = (s or "").lower().strip()
    return SPORT_ALIASES.get(s, s)


async def tsdb_get(path: str, **params):
    k = (path, tuple(sorted(params.items())))
    hit = _cache.get(k)
    if hit and time.time() - hit[0] < TTL:
        return hit[1]
    data = None
    for attempt in range(4):
        async with _http_sem:
            async with httpx.AsyncClient(timeout=20) as c:
                r = await c.get(f"{BASE}/{path}", params=params)
        if r.status_code == 429:  # rate-limited: back off and retry
            await asyncio.sleep(3 * (attempt + 1))
            continue
        r.raise_for_status()
        try:
            data = r.json() or {}
        except ValueError:
            data = {}
        break
    if data is None:
        raise RuntimeError("Stats provider rate limit reached - try again shortly")
    _cache[k] = (time.time(), data)
    return data


def _clean(n: str) -> str:
    n = re.sub(r"\b(FC|AFC|CF|SC|BC|U\d\d)\b", "", n, flags=re.I)
    return re.sub(r"\s+", " ", n).strip()


async def find_team(name: str, sport: Optional[str] = None):
    name = TEAM_ALIASES.get(name.lower().strip(), name)
    best, best_score = None, 0.0
    for q in dict.fromkeys([name, _clean(name)]):
        teams = (await tsdb_get("searchteams.php", t=q)).get("teams") or []
        if sport:
            same = [t for t in teams if norm_sport(t.get("strSport")) == sport]
            teams = same or teams
        for t in teams:
            cand = [c for c in (t.get("strTeam") or "", t.get("strTeamShort") or "",
                                t.get("strAlternate") or "") if c]
            if not cand:
                continue
            score = max(difflib.SequenceMatcher(None, _clean(name).lower(), _clean(c).lower()).ratio()
                        for c in cand)
            if score > best_score:
                best, best_score = t, score
        if best_score >= 0.6:
            break
    return best if best_score >= 0.6 else None


async def last5(team_id) -> list:
    """Newest first: [{gf, ga, home, date, opp, win}]"""
    res = (await tsdb_get("eventslast.php", id=team_id)).get("results") or []
    res = sorted(res, key=lambda e: e.get("dateEvent") or "", reverse=True)
    out = []
    for e in res:
        hs, as_ = e.get("intHomeScore"), e.get("intAwayScore")
        if hs is None or as_ is None:
            continue
        is_home = str(e.get("idHomeTeam")) == str(team_id)
        gf, ga = (int(hs), int(as_)) if is_home else (int(as_), int(hs))
        out.append(dict(gf=gf, ga=ga, home=is_home, date=e.get("dateEvent"),
                        opp=e.get("strAwayTeam") if is_home else e.get("strHomeTeam"),
                        win=1.0 if gf > ga else 0.5 if gf == ga else 0.0))
        if len(out) == 5:
            break
    return out


async def fixtures_for_day(date: str, sport_name: str):
    return (await tsdb_get("eventsday.php", d=date, s=sport_name)).get("events") or []


# =====================================================================
# 3. MONTE CARLO ENGINE
# =====================================================================
SPORTS = {
    "soccer":            dict(model="poisson", home=1.50, away=1.20, draw=True,  lines=[1.5, 2.5, 3.5], btts=True),
    "ice hockey":        dict(model="poisson", home=3.20, away=2.90, draw=True,  lines=[5.5, 6.5],      btts=False),
    "baseball":          dict(model="poisson", home=4.60, away=4.40, draw=False, lines=[],              btts=False),
    "basketball":        dict(model="normal",  home=113,  away=110,  draw=False, sd=11,  lines=[], btts=False),
    "american football": dict(model="normal",  home=23.5, away=21.5, draw=False, sd=9.5, lines=[], btts=False),
}
N_SIMS = 20000
W = np.array([5, 4, 3, 2, 1], float)  # newest match counts most


def _wavg(form, key):
    w = W[:len(form)]
    return float(np.dot(w, [m[key] for m in form]) / w.sum())


def _shrink(x, prior, n, k=3.0):
    """Small samples are unreliable: pull toward the league average (k pseudo-games)."""
    return (n * x + k * prior) / (n + k)


def _break_ties(hs, as_, rng):
    tie = hs == as_
    coin = rng.random(len(hs)) < 0.5
    return hs + (tie & coin), as_ + (tie & ~coin)


def simulate(sport: str, hf: list, af: list, n: int = N_SIMS, rng=None):
    rng = rng or np.random.default_rng()
    cfg = SPORTS.get(sport)
    if cfg is None:  # generic win/lose sport: log5 on recent win-rate
        ph = _shrink(_wavg(hf, "win"), .5, len(hf))
        pa = _shrink(_wavg(af, "win"), .5, len(af))
        p = ph * (1 - pa) / (ph * (1 - pa) + pa * (1 - ph))
        p = np.clip(p * rng.lognormal(0, .08, n), .02, .98)
        win = (rng.random(n) < p).astype(int)
        return win, 1 - win, dict(cfg=None)

    avg = (cfg["home"] + cfg["away"]) / 2
    ah, dh = _shrink(_wavg(hf, "gf"), avg, len(hf)), _shrink(_wavg(hf, "ga"), avg, len(hf))
    aa, da = _shrink(_wavg(af, "gf"), avg, len(af)), _shrink(_wavg(af, "ga"), avg, len(af))

    if cfg["model"] == "poisson":
        lh = cfg["home"] * (ah / avg) * (da / avg)
        la = cfg["away"] * (aa / avg) * (dh / avg)
        s = 0.15  # parameter uncertainty: each sim uses a slightly different strength
        hs = rng.poisson(lh * rng.lognormal(-s * s / 2, s, n))
        as_ = rng.poisson(la * rng.lognormal(-s * s / 2, s, n))
    else:
        mh = (ah + da) / 2 + (cfg["home"] - avg)
        ma = (aa + dh) / 2 + (cfg["away"] - avg)
        sd = cfg["sd"]
        hs = np.rint(rng.normal(mh + rng.normal(0, sd * .3, n), sd)).clip(0)
        as_ = np.rint(rng.normal(ma + rng.normal(0, sd * .3, n), sd)).clip(0)
        lh, la = mh, ma
    if not cfg["draw"]:
        hs, as_ = _break_ties(hs, as_, rng)
    return hs, as_, dict(cfg=cfg, exp_home=float(lh), exp_away=float(la))


_SKIP = ("half", "quarter", "period", "corner", "card", "handicap", "asian", "set", "booking",
         "exact", "correct", "first", "last", "next", "minute", "player", "odd/even")


def _side(o, home, away):
    o = o.lower().strip()
    if o in ("home", "1") or o == home.lower():
        return "H"
    if o in ("draw", "x"):
        return "D"
    if o in ("away", "2") or o == away.lower():
        return "A"


def resolve(market, outcome, spec, home, away, hs, as_):
    """Boolean array (selection wins in each sim) or None if market unsupported."""
    m, o = (market or "").lower().strip(), (outcome or "").lower().strip()
    if any(x in m for x in _SKIP):
        return None
    tot = hs + as_
    if m.startswith("1x2") or "moneyline" in m or "money line" in m or "winner" in m \
            or m in ("match result", "home/away"):
        s = _side(o, home, away)
        return {"H": hs > as_, "D": hs == as_, "A": as_ > hs}.get(s)
    if "double chance" in m:
        k = o.replace("home", "1").replace("draw", "x").replace("away", "2").replace("or", "").replace(" ", "")
        return {"1x": hs >= as_, "x2": as_ >= hs, "12": hs != as_}.get(k)
    if "over/under" in m or "o/u" in m or m.startswith("total") or m == "goals":
        num = re.search(r"(\d+(?:\.\d+)?)", spec or "") or re.search(r"(\d+(?:\.\d+)?)", o)
        if not num:
            return None
        line = float(num.group(1))
        if o.startswith("over"):
            return tot > line
        if o.startswith("under"):
            return tot < line
        return None
    if "gg/ng" in m or "both teams" in m or "btts" in m:
        both = (hs > 0) & (as_ > 0)
        if o in ("yes", "gg"):
            return both
        if o in ("no", "ng"):
            return ~both
    return None


def candidates(sport, home, away):
    cfg = SPORTS.get(sport)
    if cfg is None or not cfg["draw"]:
        return [(f"{home} to win", "1X2", "Home", ""), (f"{away} to win", "1X2", "Away", "")]
    c = [(f"{home} to win", "1X2", "Home", ""), (f"{away} to win", "1X2", "Away", ""),
         (f"{home} or Draw (1X)", "Double Chance", "Home or Draw", ""),
         (f"Draw or {away} (X2)", "Double Chance", "Draw or Away", "")]
    for L in cfg["lines"]:
        c += [(f"Over {L}", "Over/Under", f"Over {L}", f"total={L}"),
              (f"Under {L}", "Over/Under", f"Under {L}", f"total={L}")]
    if cfg["btts"]:
        c += [("Both teams to score", "GG/NG", "Yes", ""), ("Not both teams to score", "GG/NG", "No", "")]
    return c


def prob_with_spread(mask, batches=10):
    parts = [float(p.mean()) for p in np.array_split(mask, batches)]
    return float(mask.mean()), float(np.std(parts))


# =====================================================================
# 4. ANALYSIS
# =====================================================================
def form_str(f):
    return "".join("W" if m["win"] == 1 else "D" if m["win"] == .5 else "L" for m in f)


def verdict(p):
    return "STRONG" if p >= .70 else "LEAN" if p >= .55 else "RISKY" if p >= .40 else "AVOID"


async def analyze_teams(sport, home_id, away_id):
    hf, af = await asyncio.gather(last5(home_id), last5(away_id))
    if len(hf) < 3 or len(af) < 3:
        return None
    hs, as_, meta = simulate(sport, hf, af)
    return hs, as_, meta, hf, af


async def analyze_event(ev):
    sport = norm_sport(ev.get("sport"))
    home, away = await asyncio.gather(find_team(ev["home"], sport), find_team(ev["away"], sport))
    if not home or not away:
        return {**ev, "status": "no_data", "note": "Team not found in stats provider"}
    r = await analyze_teams(sport, home["idTeam"], away["idTeam"])
    if r is None:
        return {**ev, "status": "no_data", "note": "Fewer than 3 recent matches available"}
    hs, as_, meta, hf, af = r
    out = {**ev, "status": "ok", "sport_key": sport,
           "form_home": form_str(hf), "form_away": form_str(af),
           "last5_home": hf, "last5_away": af,
           "exp_home": meta.get("exp_home"), "exp_away": meta.get("exp_away"),
           "sims": int(len(hs))}
    if ev.get("market"):
        mask = resolve(ev["market"], ev["outcome"], ev.get("spec", ""), ev["home"], ev["away"], hs, as_)
        if mask is None:
            out["selection"] = {"supported": False}
        else:
            p, sd = prob_with_spread(mask)
            sel = {"supported": True, "prob": p, "spread": sd, "verdict": verdict(p),
                   "fair_odds": 1 / max(p, 1e-6)}
            if ev.get("odds"):
                sel["edge"] = p * ev["odds"] - 1  # >0 means the model sees value
            out["selection"] = sel
    alts = []
    for label, mk, oc, sp in candidates(sport, ev["home"], ev["away"]):
        m = resolve(mk, oc, sp, ev["home"], ev["away"], hs, as_)
        if m is not None:
            alts.append({"label": label, "prob": float(m.mean())})
    out["alternatives"] = sorted(alts, key=lambda x: -x["prob"])[:4]
    return out


async def safe_analyze(ev):
    try:
        return await analyze_event(ev)
    except Exception as e:
        return {**ev, "status": "no_data", "note": f"Error: {e}"}


def slip_summary(results):
    legs = [r for r in results if r.get("selection", {}).get("supported")]
    if not legs:
        return None
    cp = float(np.prod([r["selection"]["prob"] for r in legs]))
    odds = [r["odds"] for r in legs if r.get("odds")]
    total_odds = float(np.prod(odds)) if len(odds) == len(legs) else None
    weak = sorted(legs, key=lambda r: r["selection"]["prob"])[:3]
    return {"legs_scored": len(legs), "legs_total": len(results), "combined_prob": cp,
            "total_odds": total_odds, "edge": (cp * total_odds - 1) if total_odds else None,
            "weakest": [f'{w["home"]} v {w["away"]} ({w["outcome"]}) {w["selection"]["prob"]:.0%}' for w in weak]}


SPORT_QUERIES = ["Soccer", "Basketball", "Ice Hockey", "Baseball", "American Football"]


async def daily_picks(date: str, lo=5, hi=10, per_sport_fixtures=10):
    sem = asyncio.Semaphore(6)

    async def one(e, sport):
        async with sem:
            try:
                r = await analyze_teams(sport, e["idHomeTeam"], e["idAwayTeam"])
            except Exception:
                return []
        if not r:
            return []
        hs, as_, _, hf, af = r
        rows = []
        for label, mk, oc, sp in candidates(sport, e["strHomeTeam"], e["strAwayTeam"]):
            m = resolve(mk, oc, sp, e["strHomeTeam"], e["strAwayTeam"], hs, as_)
            if m is None:
                continue
            p, sd = prob_with_spread(m)
            rows.append(dict(sport=sport, league=e.get("strLeague"),
                             match=f'{e["strHomeTeam"]} v {e["strAwayTeam"]}',
                             time=e.get("strTime"), pick=label, prob=p, spread=sd, fair_odds=1 / p,
                             form_home=form_str(hf), form_away=form_str(af)))
        return rows

    tasks = []
    for sq in SPORT_QUERIES:
        try:
            fx = await fixtures_for_day(date, sq)
        except Exception:
            continue
        for e in fx[:per_sport_fixtures]:
            if e.get("idHomeTeam") and e.get("idAwayTeam"):
                tasks.append(one(e, sq.lower()))
    per_fixture = await asyncio.gather(*tasks)

    best = []
    for rows in per_fixture:  # best option per fixture: confident but not a 1.05 "odds-on" nothing
        ok = [r for r in rows if .58 <= r["prob"] <= .85 and r["spread"] < .02]
        if ok:
            best.append(max(ok, key=lambda r: r["prob"]))
    best.sort(key=lambda r: -r["prob"])

    picks, per_league, per_sport = [], {}, {}
    for r in best:  # diversity: max 2 per league, 4 per sport
        if per_league.get(r["league"], 0) >= 2 or per_sport.get(r["sport"], 0) >= 4:
            continue
        picks.append(r)
