import asyncio, datetime as dt, re, time
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from booking import load_sportybet, load_bet9ja, parse_manual
from analysis import safe_analyze, slip_summary, daily_picks
from page import PAGE

app = FastAPI(title="Bet Code Analyzer")

_rl = {}


def limiter(request: Request):
    fwd = request.headers.get("x-forwarded-for")
    ip = fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "?")
    now = time.time()
    q = [t for t in _rl.get(ip, []) if now - t < 60]
    if len(q) >= 20:
        raise HTTPException(429, "Too many requests - wait a minute and try again.")
    q.append(now)
    _rl[ip] = q


class AnalyzeReq(BaseModel):
    code: str = ""
    bookmaker: str = "sportybet"
    country: str = "ng"
    manual: str = ""


@app.post("/api/analyze", dependencies=[Depends(limiter)])
async def analyze(req: AnalyzeReq):
    try:
        if req.manual.strip():
            events = parse_manual(req.manual)
        else:
            code = req.code.strip()
            if not re.fullmatch(r"[A-Za-z0-9]{4,20}", code):
                raise ValueError("Booking code should be letters/numbers only (4-20 characters).")
            if req.bookmaker == "bet9ja":
                events = await load_bet9ja(code)
            else:
                if not re.fullmatch(r"[a-z]{2}", req.country):
                    raise ValueError("Bad country code.")
                events = await load_sportybet(code, req.country)
    except Exception as e:
        raise HTTPException(400, f"Could not load slip: {e}")
    events = events[:30]
    results = await asyncio.gather(*[safe_analyze(e) for e in events])
    return {"events": results, "slip": slip_summary(results)}


PICKS_CACHE = {}
PICKS_JOBS = {}
PICKS_ERR = {}


async def _run_picks(date):
    try:
        res = await daily_picks(date)
        PICKS_CACHE[date] = (time.time(), 1800 if res["count"] >= 5 else 300, res)
    except Exception as e:
        PICKS_ERR[date] = str(e)


@app.get("/api/picks", dependencies=[Depends(limiter)])
async def picks(date: Optional[str] = None):
    try:
        date = dt.date.fromisoformat(date).isoformat() if date else dt.date.today().isoformat()
    except ValueError:
        raise HTTPException(400, "Bad date")
    hit = PICKS_CACHE.get(date)
    if hit and time.time() - hit[0] < hit[1]:
        return {"status": "done", **hit[2]}
    job = PICKS_JOBS.get(date)
    if job and not job.done():
        return {"status": "running"}
    if date in PICKS_ERR:
        raise HTTPException(500, PICKS_ERR.pop(date))
    PICKS_JOBS[date] = asyncio.create_task(_run_picks(date))
    return {"status": "running"}


@app.get("/health")
async def health():
    return {"ok": True}


@app.get("/", response_class=HTMLResponse)
async def home():
    return PAGE
