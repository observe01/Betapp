# =====================================================================
# 6. FRONTEND (served at "/")
# =====================================================================
PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Bet Code Analyzer</title>
<style>
 body{font-family:system-ui,sans-serif;background:#0f1419;color:#e6e6e6;margin:0}
 main{max-width:960px;margin:auto;padding:16px}
 h1{font-size:1.4rem} .tabs button{background:#1c2530;color:#ddd;border:0;padding:10px 16px;cursor:pointer;border-radius:6px 6px 0 0}
 .tabs button.on{background:#2a7de1;color:#fff}
 .card{background:#1c2530;border-radius:8px;padding:14px;margin:10px 0}
 input,select,textarea{background:#0f1419;color:#eee;border:1px solid #334;border-radius:6px;padding:8px;width:100%;box-sizing:border-box;margin:4px 0}
 .row{display:flex;gap:8px} .row>*{flex:1} button.go{background:#2a7de1;color:#fff;border:0;padding:10px 18px;border-radius:6px;cursor:pointer;margin-top:6px}
 .tag{padding:2px 8px;border-radius:10px;font-size:.75rem;font-weight:700}
 .STRONG{background:#1f8a4c}.LEAN{background:#9a8a1f}.RISKY{background:#b86a1f}.AVOID{background:#b02a2a}
 .bar{height:6px;background:#334;border-radius:3px}.bar>div{height:6px;background:#2a7de1;border-radius:3px}
 small,.muted{color:#9aa7b4} .warn{background:#3a2d12;border-left:4px solid #e0a020;padding:8px 12px;border-radius:4px;font-size:.85rem}
 table{width:100%;border-collapse:collapse} td,th{padding:6px;border-bottom:1px solid #2c3948;text-align:left;font-size:.85rem}
 .scroll{overflow-x:auto}
</style></head><body><main>
<h1>⚽🏀 Bet Code Analyzer</h1>
<div class="warn">Probabilities are model estimates from only the last 5 matches. They are not guarantees and bookmakers build in a margin. 18+. Gamble responsibly.</div>
<div class="tabs" style="margin-top:12px"><button id="t1" class="on" onclick="tab(1)">Analyze booking code</button><button id="t2" onclick="tab(2)">Daily picks</button></div>

<section id="p1">
 <div class="card">
  <div class="row"><select id="bk"><option value="sportybet">SportyBet</option><option value="bet9ja">Bet9ja</option></select>
   <select id="cc"><option>ng</option><option>gh</option><option>ke</option><option>tz</option><option>ug</option><option>za</option></select></div>
  <input id="code" placeholder="Booking code e.g. A1B2C3" autocapitalize="characters">
  <details><summary class="muted">Optional: paste the slip manually instead</summary>
   <textarea id="manual" rows="4" placeholder="Arsenal vs Chelsea | 1X2 | Home | 1.85 | football&#10;Lakers vs Celtics | Moneyline | Away | 2.1 | basketball"></textarea></details>
  <button class="go" onclick="analyze()">Run 20,000 simulations / match</button> <span id="s1" class="muted"></span>
 </div><div id="out1"></div>
</section>

<section id="p2" style="display:none">
 <div class="card"><input type="date" id="dt" style="width:auto"> <button class="go" onclick="picks()">Get picks</button> <span id="s2" class="muted"></span>
 <p class="muted">Odds shown are model "fair odds" (1/probability). Only back a pick if your bookmaker offers higher odds.</p></div><div id="out2"></div>
</section>

<script>
const $=id=>document.getElementById(id), pc=x=>(x*100).toFixed(0)+'%';
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
$('dt').valueAsDate=new Date();
function tab(n){[1,2].forEach(i=>{$('p'+i).style.display=i==n?'':'none';$('t'+i).className=i==n?'on':''})}
async function api(url,opt){const r=await fetch(url,opt);let j={};try{j=await r.json()}catch(e){}
 if(!r.ok)throw new Error(j.detail||('Server error '+r.status));return j}

async function analyze(){
 $('s1').textContent='Loading & simulating…';$('out1').innerHTML='';
 try{
  const j=await api('/api/analyze',{method:'POST',headers:{'Content-Type':'application/json'},
   body:JSON.stringify({code:$('code').value,bookmaker:$('bk').value,country:$('cc').value,manual:$('manual').value})});
  let h='';
  if(j.slip){const s=j.slip;h+=`<div class="card"><b>Slip summary</b><br>Combined win probability: <b>${pc(s.combined_prob)}</b> (${s.legs_scored}/${s.legs_total} legs scored)
   ${s.total_odds?` · Total odds ${s.total_odds.toFixed(2)} · Expected value ${(s.edge*100).toFixed(0)}%`:''}
   <br><small>Weakest legs: ${s.weakest.map(esc).join(' | ')}</small></div>`}
  for(const e of j.events){
   h+=`<div class="card"><b>${esc(e.home)} v ${esc(e.away)}</b> <small>${esc(e.league||'')} ${esc(e.sport||'')}</small><br>`;
   if(e.status!=='ok'){h+=`<span class="muted">⚠ ${esc(e.note)}</span></div>`;continue}
   h+=`<small>Form (newest first): ${esc(e.form_home)} vs ${esc(e.form_away)}${e.exp_home!=null?` · Expected score ${e.exp_home.toFixed(1)}–${e.exp_away.toFixed(1)}`:''}</small>`;
   const s=e.selection;
   if(s?.supported){h+=`<p>Your pick: <b>${esc(e.market)} → ${esc(e.outcome)}</b> @ ${e.odds??'?'}
     <span class="tag ${s.verdict}">${s.verdict}</span><br>Win prob <b>${pc(s.prob)}</b> (±${(s.spread*100).toFixed(1)}), fair odds ${s.fair_odds.toFixed(2)}
     ${s.edge!=null?` · edge ${(s.edge*100).toFixed(0)}%`:''}</p><div class="bar"><div style="width:${s.prob*100}%"></div></div>`}
   else if(s){h+=`<p class="muted">Market "${esc(e.market)}" isn't supported by the simulator yet.</p>`}
   h+=`<small>Best alternatives: ${e.alternatives.map(a=>`${esc(a.label)} ${pc(a.prob)}`).join(' · ')}</small></div>`}
  $('out1').innerHTML=h;$('s1').textContent='';
 }catch(err){$('s1').textContent='';$('out1').innerHTML=`<div class="card">❌ ${esc(err.message)}</div>`}
}

async function picks(){
 $('s2').textContent='Scanning fixtures… this can take a few minutes. Keep this page open.';$('out2').innerHTML='';
 try{
  let j;
  for(let i=0;i<150;i++){
   j=await api('/api/picks?date='+$('dt').value);
   if(j.status==='done')break;
   await new Promise(r=>setTimeout(r,4000));
  }
  if(j.status!=='done')throw new Error('Still working - tap "Get picks" again in a minute.');
  let h=`<div class="card"><b>${j.count} picks</b> from ${j.fixtures_scanned} fixtures · combined fair odds ${j.combined_fair_odds?.toFixed(1)??'-'} ${j.note?`<br><small>${esc(j.note)}</small>`:''}</div>
  <div class="scroll"><table><tr><th>Sport / League</th><th>Match</th><th>Pick</th><th>Prob</th><th>Fair odds</th><th>Form H/A</th></tr>`;
  for(const p of j.picks)h+=`<tr><td>${esc(p.sport)}<br><small>${esc(p.league)}</small></td><td>${esc(p.match)}<br><small>${esc(p.time||'')}</small></td>
   <td><b>${esc(p.pick)}</b></td><td>${pc(p.prob)}</td><td>${p.fair_odds.toFixed(2)}</td><td>${esc(p.form_home)} / ${esc(p.form_away)}</td></tr>`;
  $('out2').innerHTML=h+'</table></div>';$('s2').textContent='';
 }catch(err){$('s2').textContent='';$('out2').innerHTML=`<div class="card">❌ ${esc(err.message)}</div>`}
}
</script></main></body></html>"""


@app.get("/", response_class=HTMLResponse)
async def home():
    return PAGE
