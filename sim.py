
import re
import numpy as np

SPORTS = {
    "soccer":            dict(model="poisson", home=1.50, away=1.20, draw=True,  lines=[1.5, 2.5, 3.5], btts=True),
    "ice hockey":        dict(model="poisson", home=3.20, away=2.90, draw=True,  lines=[5.5, 6.5],      btts=False),
    "baseball":          dict(model="poisson", home=4.60, away=4.40, draw=False, lines=[],              btts=False),
    "basketball":        dict(model="normal",  home=113,  away=110,  draw=False, sd=11,  lines=[], btts=False),
    "american football": dict(model="normal",  home=23.5, away=21.5, draw=False, sd=9.5, lines=[], btts=False),
}
N_SIMS = 20000
W = np.array([5, 4, 3, 2, 1], float)


def _wavg(form, key):
    w = W[:len(form)]
    return float(np.dot(w, [m[key] for m in form]) / w.sum())


def _shrink(x, prior, n, k=3.0):
    return (n * x + k * prior) / (n + k)


def _break_ties(hs, as_, rng):
    tie = hs == as_
    coin = rng.random(len(hs)) < 0.5
    return hs + (tie & coin), as_ + (tie & ~coin)


def simulate(sport, hf, af, n=N_SIMS, rng=None):
    rng = rng or np.random.default_rng()
    cfg = SPORTS.get(sport)
    if cfg is None:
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
        s = 0.15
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
    m, o = (market or "").lower().strip(), (outcome or "").lower().strip()
    if any(x in m for x in _SKIP):
        return None
    tot = hs + as_
    if m.startswith("1x2") or "moneyline" in m or "money line" in m or "winner" in m \
            or m in ("match result", "home/away"):
        s = _side(o, home, away)
        return {"H": hs > as_, "D": hs == as_, "A": as_ > hs}.get(s)
    if "double chance" in m:
        k = o.replace("home", "1").replace("draw", "x").replace("away", "2")
        k = k.replace("or", "").replace(" ", "")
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
        c += [("Both teams to score", "GG/NG", "Yes", ""),
              ("Not both teams to score", "GG/NG", "No", "")]
    return c


def prob_with_spread(mask, batches=10):
    parts = [float(p.mean()) for p in np.array_split(mask, batches)]
    return float(mask.mean()), float(np.std(parts))
