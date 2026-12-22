import asyncio, difflib, os, re, time
from typing import Optional
import httpx

KEY = os.getenv("TSDB_KEY", "3")
BASE = f"https://www.thesportsdb.com/api/v1/json/{KEY}"
_cache = {}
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
                "inter": "Inter Milan", "atl madrid": "Atletico Madrid",
                "atletico": "Atletico Madrid", "bayern": "Bayern Munich",
                "psg": "Paris Saint-Germain", "dortmund": "Borussia Dortmund",
                "leverkusen": "Bayer Leverkusen",
                "la lakers": "Los Angeles Lakers", "la clippers": "Los Angeles Clippers"}


def norm_sport(s):
    s = (s or "").lower().strip()
    return SPORT_ALIASES.get(s, s)


async def tsdb_get(path, **params):
    k = (path, tuple(sorted(params.items())))
    hit = _cache.get(k)
    if hit and time.time() - hit[0] < TTL:
        return hit[1]
    data = None
    for attempt in range(4):
        async with _http_sem:
            async with httpx.AsyncClient(timeout=20) as c:
                r = await c.get(f"{BASE}/{path}", params=params)
        if r.status_code == 429:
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


def _clean(n):
    n = re.sub(r"\b(FC|AFC|CF|SC|BC|U\d\d)\b", "", n, flags=re.I)
    return re.sub(r"\s+", " ", n).strip()


async def find_team(name, sport=None):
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


async def last5(team_id):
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


async def fixtures_for_day(date, sport_name):
    return (await tsdb_get("eventsday.php", d=date, s=sport_name)).get("events") or []
