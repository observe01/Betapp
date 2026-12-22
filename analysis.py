
import asyncio
import numpy as np
from stats import find_team, last5, norm_sport, fixtures_for_day
from sim import simulate, resolve, candidates, prob_with_spread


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
                sel["edge"] = p * ev["odds"] - 1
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
            "weakest": [f'{w["home"]} v {w["away"]} ({w["outcome"]}) {w["selection"]["prob"]:.0%}'
                        for w in weak]}


SPORT_QUERIES = ["Soccer", "Basketball", "Ice Hockey", "Baseball", "American Football"]


async def daily_picks(date, lo=5, hi=10, per_sport_fixtures=10):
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
                             time=e.get("strTime"), pick=label, prob=p, spread=sd,
                             fair_odds=1 / max(p, 1e-6),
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
    for rows in per_fixture:
        ok = [r for r in rows if .58 <= r["prob"] <= .85 and r["spread"] < .02]
        if ok:
            best.append(max(ok, key=lambda r: r["prob"]))
    best.sort(key=lambda r: -r["prob"])

    picks, per_league, per_sport = [], {}, {}
    for r in best:
        if per_league.get(r["league"], 0) >= 2 or per_sport.get(r["sport"], 0) >= 4:
            continue
        picks.append(r)
        per_league[r["league"]] = per_league.get(r["league"], 0) + 1
        per_sport[r["sport"]] = per_sport.get(r["sport"], 0) + 1
        if len(picks) == hi:
            break
    combined = float(np.prod([p["fair_odds"] for p in picks])) if picks else None
    note = None if len(picks) >= lo else "Fewer than 5 qualified (few fixtures today, or the free data API is limiting requests)."
    return {"date": date, "count": len(picks), "enough": len(picks) >= lo, "picks": picks,
            "combined_fair_odds": combined, "fixtures_scanned": len(tasks), "note": note}
