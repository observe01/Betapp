import os, re
import httpx

UA = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
BET9JA_URL = os.getenv(
    "BET9JA_URL",
    "https://sports.bet9ja.com/desktop/feapi/PlaceBetAuthAsync/GetBookedBet?BOOKCODE={code}",
)


def _ev(home, away, sport="", league="", kickoff=None, market="", outcome="", spec="", odds=None):
    return dict(home=home, away=away, sport=sport, league=league, kickoff=kickoff,
                market=market, outcome=outcome, spec=spec or "", odds=odds)


async def load_sportybet(code, country="ng"):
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
                          sport.get("name", ""),
                          f"{cat.get('name', '')} {tour.get('name', '')}".strip(),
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


async def load_bet9ja(code):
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


def parse_manual(text):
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
