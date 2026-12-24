'use strict';
const $=id=>document.getElementById(id);
const replay = new URLSearchParams(location.search).get('mode') === 'replay';
if (replay) document.getElementById('tasks-entry').href = 'tasks.html?mode=replay';
const storeKey = replay ? 'vector-terminal-demo-v1' : 'vector-terminal-yahoo-paper-v1';
const newAccount = ()=>replay ? Desk.create() : Desk.createLive(Date.now());
let s = newAccount(), marketQuotes = [];
try {
  const saved = JSON.parse(localStorage.getItem(storeKey));
  if (saved?.schema===1 && !!saved.live===!replay && saved.positions?.length===Desk.symbols.length) s=saved;
} catch {}

async function pollEquities() {
  try {
    const response = await fetch('/api/equities', {cache:'no-store', signal:AbortSignal.timeout(15000)});
    if (!response.ok) throw new Error('Quote feed unavailable');
    const receivedAt = Date.now();
    marketQuotes = Desk.quotesAtReceipt(await response.json(), receivedAt);
  } catch {
    marketQuotes = [];
  }
  setTimeout(pollEquities, 10000);
}
function save(){try{localStorage.setItem(storeKey,JSON.stringify(s))}catch{}}
let page=location.hash==='#news'?'News Desk':'Overview',tab='Fills',range='Session',view=null,hold=null,toastTimer,chartPoint=null;
const fmt=(n,d=0)=>n.toLocaleString('en-US',{minimumFractionDigits:d,maximumFractionDigits:d});
const usd=(n,d=0)=>(n<0?'−$':'$')+fmt(Math.abs(n),d);
const signed=n=>(n>=0?'+':'−')+'$'+fmt(Math.abs(n),0);
const million=n=>'$'+fmt(n/1e6,2)+'m';
const marketTime = {timeZone:'America/New_York',hour:'2-digit',minute:'2-digit',hourCycle:'h23'};
const marketMinuteFormat = new Intl.DateTimeFormat('en-US',marketTime);
const tradeTimeFormat = new Intl.DateTimeFormat('en-US',{...marketTime,second:'2-digit'});
const time=(t,short=false)=>replay ? new Date(t).toISOString().slice(11,short?16:19) :
  (short?marketMinuteFormat:tradeTimeFormat).format(t);
const eventTime = t=>!t ? '—' : replay ? time(t)+' ET' : sessionTimeFormat.format(t);
const quotePrice = p=>Number.isFinite(p) ? usd(p,2) : '—';
const easternClockOptions = {
  timeZone: 'America/New_York', hour: '2-digit', minute: '2-digit', second: '2-digit',
  hourCycle: 'h23', timeZoneName: 'short'
};
const easternTimeFormat = new Intl.DateTimeFormat('en-US', easternClockOptions);
const sessionTimeFormat = new Intl.DateTimeFormat('en-US', {
  ...easternClockOptions, month: 'short', day: 'numeric', year: 'numeric'
});

function updateEasternClocks() {
  const now = new Date(Date.now());
  const timestamp = now.toISOString();
  const headerClock = $('clock');
  headerClock.dateTime = timestamp;
  headerClock.textContent = easternTimeFormat.format(now);

  const sessionClock = $('session-clock');
  if (sessionClock) {
    sessionClock.dateTime = timestamp;
    sessionClock.textContent = sessionTimeFormat.format(now);
  }
}

const icons={bell:'M18 8a6 6 0 0 0-12 0c0 7-3 8-3 10h18c0-2-3-3-3-10 M10 21h4',account:'M3 7h18v14H3z M8 7V4h8v3 M3 12h18',chev:'m8 10 4 4 4-4',shield:'M12 2 4 5v6c0 5 4 8 8 11 4-3 8-6 8-11V5z M8 12l3 3 5-6',pnl:'m2 17 6-6 4 3 8-9 M15 5h5v5',nav:'M3 8h18v12H3z M3 8l14-5v5 M16 13h5',gross:'m2 8 10-5 10 5-10 5z M2 12l10 5 10-5 M2 16l10 5 10-5',latency:'M2 12h5l3-8 4 16 3-8h5',alert:'m12 3 10 18H2z M12 9v5 M12 17v.1',strat0:'M3 7h5l3 5h3l3-5h4 M3 17h5l3-5h3l3 5h4',strat1:'m3 17 5-5 4 3 8-10 M15 5h5v5',strat2:'M2 12h4l3-7 5 14 3-7h5',clock:'M12 3a9 9 0 1 0 .01 0 M12 7v6l4 2'};
function icon(name){return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="'+icons[name]+'"/></svg>'}
function notify(message){$('toast').textContent=message;clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('toast').textContent='',3000)}
function kv(a,b){return '<div class="kv"><span>'+a+'</span><b>'+b+'</b></div>'}
function button(action,label,primary=false){return '<button class="'+(primary?'primary':'secondary')+'" data-action="'+action+'">'+label+'</button>'}
function flag(state){return '<span class="pill '+(state==='Running'?'running':'paused')+'">'+state+'</span>'}
function spark(points,color){
 const min=Math.min(...points),max=Math.max(...points);
 const d=points.map((n,i)=>(i?'L':'M')+(i*60/(points.length-1)).toFixed(1)+' '+(24-(n-min)/(max-min||1)*20).toFixed(1)).join(' ');
 return '<svg class="mini" viewBox="0 0 62 28" aria-hidden="true"><path d="'+d+' L60 28H0Z" fill="'+color+'" opacity=".08"/><path d="'+d+'" fill="none" stroke="'+color+'" stroke-width="1.7"/></svg>';
}
function latency(t){return 12+Math.round(2*Math.sin(t*.17)+Math.sin(t*.42))}
function metrics(){
 const hist=s.history.filter((_,i)=>i%8===0).map(x=>x[1]);
 const cards=[['pnl','Session P&L',signed(s.pnl),'<span class="up">'+(s.pnl>=0?'+':'')+fmt(s.pnl/Desk.openingNAV*100,2)+'%</span> this session',spark(hist,'#60d7a5'),'performance'],['nav','Net asset value',million(Desk.openingNAV+s.pnl),'USD base currency',spark(hist,'#a1aab2'),'valuation'],['gross','Gross exposure',million(Desk.gross(s)),fmt(Desk.gross(s)/s.limit*100,1)+'% of risk limit','','exposure'],['latency','Order latency',latency(s.ticks)+' <small>ms</small>','Simulated p95 · 5 min',spark(Array.from({length:20},(_,i)=>latency(s.ticks+i-19)),'#80b6cd'),'health']];
 $('metrics').innerHTML=cards.map(([ic,label,val,cap,mini,action],i)=>'<button class="metric" data-action="'+action+'"><span class="metriclabel">'+icon(ic)+label+'</span><div class="value '+(i===0?(s.pnl>=0?'up':'down'):'')+'">'+val+'</div><div class="caption">'+cap+'</div>'+mini+'</button>').join('');
}
function quotes(now){
 const bySymbol = new Map(marketQuotes.map(q=>[q.symbol,q]));
 const states = Desk.symbols.map((symbol,k)=>{
   const q = bySymbol.get(symbol), state = Desk.quoteStatus(q,now);
   return state==='Recent' && q.timestamp*1000 < s.positions[k].quoteTime ? 'Stale' : state;
 });
 const recent = states.filter(state=>state==='Recent').length;
 const status = replay ? 'Incident replay' : location.protocol==='file:' ? 'Open the dashboard launcher for Yahoo quotes' :
   recent ? 'Yahoo Finance · '+recent+'/'+Desk.symbols.length+' recent quotes' :
   'Yahoo Finance · '+(states.find(state=>state!=='Unavailable') || 'Waiting for quotes');
 const notice = replay ? '' : Desk.sessionNotice(now);
 $('feedlabel').textContent = notice ? notice+' \u00b7 '+status : status;
 $('feedlabel').title = replay ? '' : Desk.calendar.version+' through '+Desk.calendar.through+' ET';
 $('chart-source').textContent = replay ? 'Simulated feed / 2s refresh' : status;
 $('chart-status').hidden = !replay && !recent;
 $('tickers').innerHTML=s.positions.map((p,k)=>{
   const previous = replay ? Desk.previous[k] : p.previousClose;
   const pc = p.price && previous ? (p.price/previous-1)*100 : null;
   const label = replay ? 'Replay' : states[k]+(p.quoteTime ? ' \u00b7 Last mark '+eventTime(p.quoteTime) : '');
   return '<button class="ticker" data-row="q'+k+'" title="'+label+'"><b>'+p.symbol+'</b><span>'+
     (p.price===null?'—':fmt(p.price,2))+'</span>'+(pc===null?'':'<em class="'+(pc>=0?'up':'down')+'">'+
     (pc>=0?'+':'')+fmt(pc,2)+'%</em>')+'</button>';
 }).join('');
}
function chart(){
 $('ranges').innerHTML=['1H','3H','Session'].map(r=>'<button data-range="'+r+'" class="'+(range===r?'active':'')+'">'+r+'</button>').join('');
 const series=s.history.filter(p=>range==='Session'||p[0]>=s.now-(range==='1H'?1:3)*3600000);
 if(replay&&series.at(-1)?.[0]!==s.now)series.push([s.now,s.pnl]);
 if(!series.length){
   $('chart').innerHTML='<p class="empty">'+(s.history.length?'No marks in this range.':'Waiting for Yahoo Finance marks for all positions.')+'</p>';
   $('chartwindow').textContent='';
   return;
 }
 const w=Math.max(280,$('chart').clientWidth),h=$('chart').clientHeight||197,left=43,right=w-9,top=12,bottom=h-26;
 const values=series.map(p=>p[1]),lo=Math.floor(Math.min(...values)/5000)*5000,hi=Math.max(lo+5000,Math.ceil(Math.max(...values)/5000)*5000),t0=series[0][0],t1=series.at(-1)[0];
 const x=t=>t1===t0?right:left+(right-left)*(t-t0)/(t1-t0),y=n=>bottom-(bottom-top)*(n-lo)/(hi-lo);
 let grid='',path=series.map(([t,n],i)=>(i?'L':'M')+x(t).toFixed(1)+' '+y(n).toFixed(1)).join(' ');
 for(let i=0;i<=4;i++){const v=lo+(hi-lo)*i/4,yy=y(v);grid+='<line x1="'+left+'" x2="'+right+'" y1="'+yy+'" y2="'+yy+'" stroke="#33383d" stroke-dasharray="3 5"/><text x="0" y="'+(yy+4)+'">'+(v===0?'$0':'$'+fmt(v/1000,Number.isInteger(v/1000)?0:1)+'k')+'</text>'}
 for(let i=t0===t1?4:0;i<=4;i++){const t=t0+(t1-t0)*i/4;grid+='<text x="'+x(t)+'" y="'+(h-5)+'" text-anchor="'+(i===0?'start':i===4?'end':'middle')+'">'+time(t,true)+'</text>'}
 const latest=series.at(-1);let hover='',tip='';
 if(chartPoint!==null){const target=t0+(t1-t0)*chartPoint;const p=series.reduce((a,b)=>Math.abs(a[0]-target)<Math.abs(b[0]-target)?a:b);
 hover='<path d="M'+x(p[0])+' '+top+'V'+bottom+'" stroke="#aca293" stroke-dasharray="3 3"/><circle cx="'+x(p[0])+'" cy="'+y(p[1])+'" r="4" fill="#fff"/>';tip='<span class="tooltip" style="left:'+Math.min(w-145,Math.max(0,x(p[0])-45))+'px">'+time(p[0],true)+' · '+signed(p[1])+'</span>'}
 $('chart').innerHTML='<svg viewBox="0 0 '+w+' '+h+'" aria-hidden="true"><defs><linearGradient id="area" x2="0" y2="1" gradientUnits="objectBoundingBox"><stop stop-color="#e69349" stop-opacity=".3"/><stop offset="1" stop-color="#e69349" stop-opacity=".015"/></linearGradient></defs><g fill="#a1a8ad" font-family="Consolas,monospace" font-size="11">'+grid+'</g><path d="'+path+' L'+right+' '+bottom+'H'+left+'Z" fill="url(#area)"/><path d="'+path+'" fill="none" stroke="#ff9954" stroke-width="2.2" stroke-linejoin="round"/><circle cx="'+right+'" cy="'+y(latest[1])+'" r="5" fill="#ffa260" opacity=".2"/><circle cx="'+right+'" cy="'+y(latest[1])+'" r="2.8" fill="#ffac70"/>'+hover+'</svg>'+tip;
 $('chartwindow').textContent=t0===t1?eventTime(t1):time(t0,true)+' – '+time(t1,true)+' ET';
}
function risk(){
 const g=Desk.gross(s),ratio=g/s.limit*100,warn=Desk.severity(s)!=='clear';
 $('bell').classList.toggle('notify',warn&&!s.acknowledged);
 $('riskbody').innerHTML='<div class="riskline">Gross exposure limit</div><div class="riskval"><div><strong>'+million(g)+'</strong> <small>/ '+million(s.limit)+'</small></div><b>'+fmt(ratio,1)+'%</b></div><div class="meter"><i style="width:'+Math.min(100,ratio)+'%"></i></div><div class="risknote">'+million(s.limit-g)+' headroom</div><button class="alertcard '+(warn?'':'clear')+'" data-action="risk"><div class="alerthead"><strong>'+icon('alert')+(warn?(g>s.limit?'Gross exposure breach':'Projected limit breach'):'Exposure within limit')+'</strong><span class="chev">›</span></div><p>'+ (warn?'Exposure would reach '+million(Desk.projected(s))+' if working orders fill.':'Projected exposure is '+million(Desk.projected(s))+'.')+'</p><small>'+(warn?(s.acknowledged?'Acknowledged':'Inspect exposure'):'Inspect exposure')+'</small></button>';
}
function strategies(){
 if(page==='Strategies'){
   $('stratlist').innerHTML=s.strategies.map((st,i)=>{
     const scope=s.positions.filter((p,k)=>p.strategy===i&&(!st.rule||st.rule.instrument===-1||st.rule.instrument===k)).map(p=>p.symbol).join(' · ');
     return '<section class="strategy-card"><div class="rowbetween"><h3>'+st.name+'</h3>'+flag(st.state)+'</div><small>'+scope+' · v'+st.version+'</small><p>'+(st.rule?ruleText(st.rule):'Inventory reduction preset')+'</p><div class="actions">'+button('edit-rule-'+i,'Edit strategy',true)+button('manage'+i,'Controls')+'</div></section>';
   }).join('');
   return;
 }
 $('stratlist').innerHTML=s.strategies.map((st,i)=>'<button class="stratrow" data-row="s'+i+'"><span class="stratbadge b'+i+'">'+icon('strat'+i)+'</span><span class="stratname"><b>'+st.name+'</b><small>'+['Statistical arbitrage','Trend following','Mean reversion'][i]+'</small></span>'+flag(st.state)+'<span class="chev">›</span></button>').join('');
}
function table(){
 const tabs=['Fills','Positions','Orders','Audit'];$('tabs').innerHTML=tabs.map(t=>'<button data-tab="'+t+'" class="'+(t===tab?'active':'')+'">'+t+'</button>').join('');
 let labels,rows=[],all=page==='Activity',limit=all?160:5;
 if(tab==='Fills'){labels=['Time (ET)','Symbol','Side','Quantity','Fill price','Strategy'];const list=hold||s.fills;
 rows=list.slice(0,limit).map(f=>['f'+f.id,[eventTime(f.time),'<b>'+Desk.symbols[f.k]+'</b>','<span class="side '+f.side.toLowerCase()+'">'+f.side+'</span>',fmt(f.qty),usd(f.price,2),Desk.names[f.strategy]]]);}
 if(tab==='Positions'){labels=['Symbol','Strategy','Quantity','Mark','Market value'];rows=s.positions.map((p,i)=>['p'+i,['<b>'+p.symbol+'</b>',Desk.names[p.strategy],fmt(p.qty),quotePrice(p.price),p.price===null?'—':million(p.qty*p.price)]]);}
 if(tab==='Orders'){labels=['Time (ET)','Order','Symbol','Filled / total','Strategy','State'];rows=s.orders.slice().reverse().slice(0,limit).map(o=>['o'+o.id,[eventTime(o.time),o.id,Desk.symbols[o.k],fmt(o.filled)+' / '+fmt(o.qty),Desk.names[o.strategy],o.state]]);}
 if(tab==='Audit'){labels=['Time (ET)','Event'];rows=s.audit.slice(0,limit).map(a=>['',[eventTime(a.time),a.message]]);}
 $('table').innerHTML='<table><thead><tr>'+labels.map(l=>'<th>'+l+'</th>').join('')+'</tr></thead><tbody>'+rows.map(([id,vals])=>'<tr '+(id?'tabindex="0" data-row="'+id+'"':'')+'>'+vals.map((v,i)=>'<td class="'+(i===0?'mono':'')+'">'+v+'</td>').join('')+'</tr>').join('')+'</tbody></table>'+(!rows.length?'<div class="empty">No '+tab.toLowerCase()+' recorded yet.</div>':'');
}
function render(now=Date.now()){
 quotes(now);const over=page==='Overview', news=page==='News Desk';
 $('news-desk').hidden=!news;$('lower').hidden=news;
 $('market-label').hidden=news;$('news-label').hidden=!news;
 $('overview').hidden=!over;$('strategies').hidden=page==='Activity';$('activity').hidden=page==='Strategies';$('lower').classList.toggle('alone',!over);
 $('title').textContent=news?'News Desk':over?'Trading overview':page==='Activity'?'Trading activity':'Strategy management';
 document.querySelectorAll('nav [data-nav]').forEach(b=>{
   b.classList.toggle('selected',b.dataset.nav===page);
   if(b.dataset.nav===page)b.setAttribute('aria-current','page');else b.removeAttribute('aria-current');
 });
 if(news)return;
 $('histbtn').hidden=page==='Activity';if(over){metrics();chart();risk()}if(page!=='Activity')strategies();if(page!=='Strategies')table();
}
function selectPage(p, navigate=true){
 if(navigate && p!==page && (p==='News Desk'||page==='News Desk')){
   history.replaceState({page},'');
   history.pushState({page:p},'',p==='News Desk'?'#news':location.pathname+location.search);
   window.scrollTo(0,0);
 }
 page=p;hold=null;render();
}
window.addEventListener('popstate',e=>selectPage(location.hash==='#news'?'News Desk':e.state?.page||'Overview',false));
function dtitle(t,sub=''){return '<h2 id="dtitle">'+t+'</h2>'+(sub?'<p>'+sub+'</p>':'')}
function executionPlot(f){
 const points=s.fills.filter(p=>p.k===f.k).slice(0,24);
 if(!points.some(p=>p.id===f.id))points.push(f);
 points.sort((a,b)=>a.time-b.time);
 const low=Math.min(...points.map(p=>p.price))-.01, high=Math.max(...points.map(p=>p.price))+.01;
 const x=p=>15+310*(p.time-points[0].time)/(points.at(-1).time-points[0].time||1);
 const y=p=>12+59*(high-p.price)/(high-low);
 const marks=points.map(p=>'<g tabindex="0" role="button" aria-label="Inspect '+p.id+' at '+usd(p.price,2)+'" data-row="f'+p.id+'"><title>'+time(p.time)+' · '+p.side+' '+fmt(p.qty)+' @ '+usd(p.price,2)+'</title><circle cx="'+x(p)+'" cy="'+y(p)+'" r="9" fill="transparent"/><circle cx="'+x(p)+'" cy="'+y(p)+'" r="'+(p.id===f.id?5:3.5)+'" fill="'+(p.id===f.id?'#ff9853':'#9da6ae')+'"/></g>').join('');
 return '<h3>Recent execution prices</h3><svg viewBox="0 0 340 87" style="width:100%;background:#14181c;border-radius:5px" aria-label="Select a fill to inspect its price"><path d="'+points.map((p,i)=>(i?'L':'M')+x(p)+' '+y(p)).join(' ')+'" fill="none" stroke="#606a73"/>'+marks+'</svg><div class="rowbetween caption"><span>'+time(points[0].time,true)+' ET</span><span>'+time(points.at(-1).time,true)+' ET</span></div>';
}
function flattenReview(plan){
 const p=s.positions[plan.k],total=Math.abs(plan.qty);
 const side=plan.side==='SELL'?'Sell to close':'Buy to cover';
 const list=plan.sizes.map((q,i)=>kv('Market order '+(i+1),plan.side+' '+fmt(q)+' shares')).join('');
 const cancels=plan.cancel.map(o=>kv(o.id,o.side+' '+fmt(o.remaining)+' working')).join('');
 return dtitle('Flatten '+p.symbol,'Paper Alpha · '+Desk.names[p.strategy])
   +'<div class="flatten-summary"><span>'+side+'</span><strong>'+fmt(total)+' shares</strong><small>Estimated value '+usd(total*plan.price,2)+' at '+usd(plan.price,2)+' per share</small></div>'
   +'<h3>Closing orders</h3>'+list+kv('Target position','0 shares')
   +(cancels?'<h3>Cancel before closing</h3>'+cancels:'')
   +'<p>Confirmation cancels the listed working orders and submits the closing orders. Fills use the simulated market price at execution.</p>'
   +'<div class="actions">'+button('flatten-submit','Confirm flatten',true)+button('flatten-back','Go back')+'</div>';
}
function flattenControl(k){
 const p=s.positions[k],orders=p.flattenId?s.orders.filter(o=>o.flattenId===p.flattenId):[];
 const active=Desk.open(s,p.strategy).some(o=>o.k===k&&o.flattenId);
 let summary='';
 if(orders.length){
   const total=orders.reduce((n,o)=>n+o.qty,0),filled=orders.reduce((n,o)=>n+o.filled,0);
   const pending=orders.some(o=>o.state==='Cancel pending')||p.cancelFlattenTick!=null;
   const canceled=orders.some(o=>o.state==='Canceled');
   const state=pending?'Cancellation pending':active?'Closing position':canceled?'Flatten canceled':p.qty?'Previous close filled':'Position flat';
   let control='';
   if(pending)control='<p role="status">Reconciling closing orders. A fill can still arrive.</p>';
   else if(active)control='<div class="actions">'+button('cancel-flatten-'+p.flattenId,'Cancel flatten')+'</div>';
   else if(p.qty&&s.cmd?.i!==p.strategy)control='<div class="actions">'+button('flatten-review',canceled?'Preview remaining close':'Flatten position',true)+'</div>';
   const links=orders.map(o=>'<button class="detailitem" data-row="o'+o.id+'">'+o.id+' · '+o.side+' '+fmt(o.qty)+'<small>'+o.state+' · '+fmt(o.filled)+' filled</small></button>').join('');
   summary='<section class="flatten-summary"><span>'+state+'</span><strong>'+usd(Math.abs(p.qty*p.price),2)+'</strong><small>Remaining '+p.symbol+' exposure · '+fmt(Math.abs(p.qty))+' shares</small>'
     +'<progress aria-label="Closing shares filled" max="'+total+'" value="'+filled+'"></progress><small>'+fmt(filled)+' of '+fmt(total)+' shares filled</small></section>'
     +control+kv('Account gross exposure',usd(Desk.gross(s),2))+'<h3>Closing orders</h3>'+links;
   return summary;
 }
 if(!p.qty||active) return summary;
 if(s.cmd?.i===p.strategy) return summary+'<p>Waiting for the pending strategy command before flattening.</p>';
 return summary+'<div class="actions">'+button('flatten-review','Flatten position',true)+'</div>';
}
function ruleText(r){
 const when={always:'On every evaluation',above:'When session return ≥ '+r.threshold+'%',below:'When session return ≤ '+r.threshold+'%'}[r.trigger];
 return when+', move toward '+fmt(r.target)+' shares per symbol.';
}
function ruleEditor(i,r){
 const st=s.strategies[i];
 const opt=(v,t,selected)=>'<option value="'+v+'"'+(v===selected?' selected':'')+'>'+t+'</option>';
 const field=(name,label,min,max,step)=>'<label>'+label+'<input required type="number" name="'+name+'" min="'+min+'" max="'+max+'" step="'+step+'" value="'+r[name]+'" '+(name==='threshold'&&r.trigger==='always'?'disabled':'')+'></label>';
 return dtitle('Edit '+st.name,'Paper Alpha · Deployed v'+st.version)
   +'<form id="rule-editor" class="rule-editor"><label>Instruments<select name="instrument">'+opt(-1,'All assigned symbols',r.instrument)+s.positions.map((p,k)=>p.strategy===i?opt(k,p.symbol,r.instrument):'').join('')+'</select></label>'
   +'<label>Trading condition<select name="trigger">'+opt('always','Always evaluate',r.trigger)+opt('above','Session return at or above',r.trigger)+opt('below','Session return at or below',r.trigger)+'</select></label>'
   +'<div id="threshold-field" '+(r.trigger==='always'?'hidden':'')+'>'+field('threshold','Return threshold (%)',-1000,1000,'any')+'</div>'
   +field('target','Target shares per symbol',-1000000,1000000,1)+'<small>Positive for long, negative for short, zero for flat.</small>'
   +field('clip','Maximum shares per order',1,1000000,1)+field('max','Maximum order value (USD)',1,1000000000,1)+field('interval','Evaluation interval (seconds)',2,3600,2)
   +'<div class="actions"><button class="primary" type="submit">Preview strategy</button><button class="secondary" type="button" data-action="manage'+i+'">Discard draft</button></div></form>';
}
function rulePreview(i,r){
 const st=s.strategies[i],scope=Desk.symbols[r.instrument]||'All assigned symbols';
 const decisions=s.positions.map((p,k)=>{
   if(p.strategy!==i||r.instrument!==-1&&r.instrument!==k)return '';
   const d=Desk.ruleDecision(s,k,r);
   return kv(p.symbol,d.qty?d.side+' '+fmt(d.qty)+' shares':d.reason);
 }).join('');
 return dtitle('Preview strategy',st.name+' · v'+st.version+' → v'+(st.version+1))
   +'<p>'+ruleText(r)+'</p>'+kv('Instruments',scope)+kv('Order size cap',fmt(r.clip)+' shares')+kv('Order value cap',usd(r.max))+kv('Evaluate every',r.interval+' seconds')
   +'<h3>Decision at preview</h3>'+decisions+'<p>Deploy applies this rule to future evaluations. Existing orders keep their terms.</p>'
   +'<div class="actions">'+button('rule-deploy','Deploy strategy',true)+button('rule-back','Edit draft')+'</div>';
}
function detail(){
 if(!view)return;
 let out='',{type,id}=view;
 if(type==='quote'){
   const p=s.positions[id],previous=replay?Desk.previous[id]:p.previousClose,change=p.price-previous;
   out=dtitle(p.symbol+' quote',Desk.companies[id]+(replay?' · Simulated market data':' · Yahoo Finance'))
     +kv('Last price',quotePrice(p.price))+kv('Previous close',quotePrice(previous))
     +kv('Change',p.price&&previous?usd(change,2)+' ('+fmt(change/previous*100,2)+'%)':'—')
     +kv('Last mark',eventTime(replay?s.now:p.quoteTime))+'<div class="actions"><button class="secondary" data-row="p'+id+'">View '+p.symbol+' position</button></div>';
 }else if(type==='valuation'){
   const nav=Desk.openingNAV+s.pnl, net=Desk.net(s);
   out=dtitle('Net asset valuation','Paper Alpha · USD')
     +kv('Cash balance (implied)',usd(nav-net,2))+kv('Net marked positions',usd(net,2))
     +kv('Net asset value',usd(nav,2))+kv('Valuation time',eventTime(replay?s.now:s.history.at(-1)?.[0]));
 }else if(type==='exposure'){
   const gross=Desk.gross(s);
   const ranked=s.positions.map((p,k)=>({p,k,value:Math.abs(p.qty*p.price)})).sort((a,b)=>b.value-a.value);
   out=dtitle('Exposure by position','Paper Alpha · Ranked by absolute market value')
     +kv('Gross exposure',usd(gross))+kv('Net exposure',usd(Desk.net(s)))
     +ranked.map(({p,k,value})=>'<button class="detailitem" data-row="p'+k+'">'+p.symbol+' · '+usd(value)+'<small>'+fmt(gross?100*value/gross:0,1)+'% of gross · '+fmt(p.qty)+' shares</small></button>').join('');
 }else if(type==='limits'){
   out=dtitle('Account risk limit','Paper Alpha · Gross exposure')
     +kv('Active limit',usd(s.limit))+kv('Current headroom',usd(s.limit-Desk.gross(s)))
     +'<h3>Change limit</h3>'+form('limit','Gross exposure limit (USD)',s.limit);
 }else if(type==='alerts'){
   const level=Desk.severity(s);
   out=dtitle('Risk notifications','Paper Alpha · Active alerts');
   if(level==='clear')out+='<p>No active risk alerts.</p>';
   else out+=kv('Alert',level==='breach'?'Gross exposure breach':'Projected limit breach')
     +kv('Status',s.acknowledged?'Acknowledged':'Needs attention')
     +'<div class="actions">'+button('risk','Inspect exposure',true)+(s.acknowledged?'':button('ack','Acknowledge'))+'</div>';
 }else if(type==='account'){
   out=dtitle('Account overview','Paper Alpha · Simulated trading')
     +kv('Base currency','USD')+kv('Net asset value',usd(Desk.openingNAV+s.pnl,2))
     +kv('Open positions',s.positions.filter(p=>p.qty).length)+kv('Working orders',Desk.open(s).length)
     +'<div class="actions">'+button('desk','Simulation settings')+'</div>';
 }else if(type==='risk'){
 const os=Desk.open(s),pro=Desk.projected(s),g=Desk.gross(s),warn=Desk.severity(s)!=='clear';
 out=dtitle('Exposure review',warn?'Inspect the projected breach and manage the contributing strategy.':'Current and projected exposure are within the account limit.')+kv('Account','Paper Alpha · USD')+kv('Gross exposure',million(g))+kv('All working orders filled',million(pro))+kv('Account limit',million(s.limit))+kv('Projected headroom',million(s.limit-pro))+'<h3>Contributing orders</h3>'+ (os.map(o=>'<button class="detailitem" data-row="o'+o.id+'">'+Desk.symbols[o.k]+' · '+o.side+' '+fmt(o.qty-o.filled)+'<small>'+o.id+' · '+Desk.names[o.strategy]+' · '+o.state+'</small></button>').join('')||'<p>All working orders reconciled.</p>')+'<div class="actions">'+button('manage0','Manage StatArb US',true)+(warn&&!s.acknowledged?button('ack','Acknowledge'):'')+button('limits','View account limit')+'</div>';
 }else if(type==='rule-edit'){
 out=ruleEditor(id,view.draft);
 }else if(type==='rule-preview'){
 out=rulePreview(id,view.draft);
 }else if(type==='strategy'){
 const st=s.strategies[id],os=Desk.open(s,id);
 out=dtitle(st.name,'Paper Alpha · Strategy controls')+kv('State',flag(st.state))+kv('Working orders',os.length)+kv('Deployed configuration','v'+st.version)+kv('Current gross exposure',million(s.positions.filter(p=>p.strategy===id).reduce((a,p)=>a+Math.abs(p.qty*p.price),0)))+'<div class="actions">'+(s.cmd?'<span class="pill paused">Command pending</span>':button(st.state==='Paused'?'resume':'pause',st.state==='Paused'?'Resume strategy':'Pause new orders',true)+(os.length?button('cancel','Cancel '+os.length+' orders'):''))+'</div><p>Pausing blocks new strategy orders. Existing orders remain eligible to fill until cancellation is confirmed.</p><h3>Trading rule</h3><p>'+(st.rule?ruleText(st.rule):'Inventory reduction preset')+'</p><div class="actions">'+button('edit-rule-'+id,'Edit strategy',true)+'</div><h3>Order limit</h3>'+form('max','Maximum new order value (USD)',st.max)+'<h3>Command history</h3>'+s.audit.filter(a=>a.message.includes(st.name)||a.message.includes('cancellation')).slice(0,4).map(a=>kv(time(a.time),a.message)).join('');
 }else if(type==='order'){
 const o=s.orders.find(o=>o.id===id)||s.fills.find(f=>f.order===id);
 if(!o)return;const k=o.k;
 out=dtitle(Desk.symbols[k]+' order',o.order||o.id)+kv('Order time',eventTime(o.time))+kv('Strategy',Desk.names[o.strategy])+kv('Side',o.side)+kv('Quantity',fmt(o.qty))+kv('Filled',fmt(o.filled??o.qty))+kv('Working quantity',Desk.open(s).includes(o)?fmt(o.qty-o.filled):0)+kv('State',o.state||'Filled')+'<h3>Executions</h3>'+(s.fills.filter(f=>f.order===id).map(f=>'<button class="detailitem" data-row="f'+f.id+'">'+f.id+' · '+fmt(f.qty)+' @ '+usd(f.price,2)+'</button>').join('')||'<p>Awaiting execution.</p>')+'<div class="actions">'+button('manage'+o.strategy,'Manage strategy')+'</div>';
 }else if(type==='fill'){
 const f=s.fills.find(a=>a.id===id)||hold?.find(a=>a.id===id)||view.record;if(!f)return;view.record=f;
 out=dtitle(Desk.symbols[f.k]+' execution',f.id+' · '+Desk.companies[f.k])+kv('Fill time',eventTime(f.time))+kv('Strategy',Desk.names[f.strategy]+' · v'+f.version)+kv('Side / quantity',f.side+' · '+fmt(f.qty))+kv('Execution price',usd(f.price,2))+kv('Fill value',usd(f.qty*f.price,2))+(replay?kv('Arrival midpoint',usd(f.benchmark,4))+kv('Slippage · positive is worse',fmt((f.price/f.benchmark-1)*10000*(f.side==='BUY'?1:-1),2)+' bps'):kv('Yahoo quote time',eventTime(f.quoteTime)))+'<h3>Agent decision</h3><p>'+f.reason+'</p><div class="actions"><button class="secondary" data-row="o'+f.order+'">Inspect order '+f.order+'</button>'+button('manage'+f.strategy,'Manage strategy')+'</div>';
 }else if(type==='flatten'){
 out=flattenReview(view.plan);
 }else if(type==='position'){
 const p=s.positions[id];out=dtitle(p.symbol,Desk.companies[id])+flattenControl(id)+kv('Strategy',Desk.names[p.strategy])+kv('Quantity',fmt(p.qty))+kv('Average cost',p.qty?quotePrice(p.avg):'—')+kv('Last mark',quotePrice(p.price))+kv('Marked at',eventTime(replay?s.now:p.quoteTime))+kv('Market value',p.price===null?'—':usd(p.qty*p.price))+kv('Unrealized P&L',p.price===null?'—':signed((p.price-p.avg)*p.qty))+'<h3>Recent fills</h3>'+s.fills.filter(f=>f.k===id).slice(0,5).map(f=>'<button class="detailitem" data-row="f'+f.id+'">'+eventTime(f.time)+' · '+f.side+' '+fmt(f.qty)+' @ '+usd(f.price,2)+'</button>').join('');
 }else if(type==='performance'){
 out=dtitle('Session performance',replay?'Paper Alpha · 09:30 ET session open':'Paper Alpha · Yahoo Finance marks')+kv('Opening NAV',usd(Desk.openingNAV))+kv('Net session P&L',signed(s.pnl))+kv('Current NAV',usd(Desk.openingNAV+s.pnl))+kv('Net exposure',million(Desk.net(s)))+kv('Drawdown from session peak',signed(s.pnl-Math.max(s.pnl,...s.history.map(p=>p[1]))))+'<p>P&L moves with the signed positions and '+(replay?'simulated':'Yahoo Finance')+' marks. New fills incur a $0.003 per-share fee.</p>';
 }else if(type==='health'){
 out=dtitle('Execution health','Synthetic telemetry for the paper execution gateway.')+kv('Gateway','Connected')+kv('Simulated acknowledgment p95',latency(s.ticks)+' ms')+kv('Quote polling',replay?'2 seconds':'About 10 seconds')+kv('Last valuation',eventTime(replay?s.now:s.history.at(-1)?.[0]))+kv('Data source',replay?'Browser simulation':'Yahoo Finance');
 }else if(type==='desk'){
 out=dtitle('Simulation settings','Paper Alpha · Operator JD')+kv('Session','<time id="session-clock"></time> · US equities')+kv('Clock','New York local time')+kv('Account currency','USD')+kv('Operator','JD · Paper desk')+(replay?'<h3>Replay the incident</h3><p>Reset prices, positions, working orders, limits, and command history to the opening scenario.</p><div class="actions">'+button('reset-confirm','Reset simulation')+'</div>':'');
 }else if(type==='confirm'){
 const st=s.strategies[id];const a=view.action;
 const copy={cancel:['Cancel working orders','Request cancellation of '+Desk.open(s,id).length+' orders for '+st.name+'. A simulated partial fill can arrive before the final acknowledgment.'],reset:['Reset simulation','Replace the current paper session with the original incident, including three working orders.'],limit:['Apply account limit','Change the gross exposure limit from '+usd(s.limit)+' to '+usd(view.value)+' for Paper Alpha.'],max:['Apply strategy parameter','Change the maximum new order value from '+usd(st?.max||0)+' to '+usd(view.value||0)+' for '+(st?.name||'')+'.']};
 const entry=copy[a];out=dtitle(entry[0],entry[1])+'<div class="actions">'+button('confirm','Confirm',true)+button('back','Go back')+'</div>';
 }
 if(type==='fill'&&view.record)out+=executionPlot(view.record);
 $('detail').innerHTML=out;
 if(type==='desk') updateEasternClocks();
}
function form(key,label,val){return '<form data-setting="'+key+'"><label>'+label+'<div class="inputline"><input type="number" step="1" min="1" max="1000000000" required value="'+Math.round(val)+'"><button class="secondary" type="submit">Review</button></div></label></form>'}
function show(type,id,extra={}){view={type,id,...extra};detail();if(!$('drawer').open)$('drawer').showModal();$('drawer').scrollTop=0}
function row(key){const prefix=key[0],value=key.slice(1);show(({s:'strategy',p:'position',q:'quote',o:'order',f:'fill'})[prefix],['s','p','q'].includes(prefix)?Number(value):value)}
function close(){if($('drawer').open)$('drawer').close();view=null}
function act(a){
 if(!replay)s.now=Date.now();
 if(a.startsWith('cancel-flatten-')&&view?.type==='position'){
   const accepted=Desk.cancelFlatten(s,view.id,a.slice('cancel-flatten-'.length));
   if(accepted){save();render();notify('Flatten cancellation requested')}
   detail();return;
 }
 if(a.startsWith('edit-rule-')){
   const i=Number(a.slice('edit-rule-'.length));
   show('rule-edit',i,{draft:Desk.ruleSettings(s,i),version:s.strategies[i].version});return;
 }
 if(a==='rule-back'){show('rule-edit',view.id,{draft:view.draft,version:view.version});return}
 if(a==='rule-deploy'&&view.type==='rule-preview'){
   const i=view.id;
   if(Desk.deployRule(s,i,view.version,view.draft)){save();render();show('strategy',i);notify('Strategy v'+s.strategies[i].version+' deployed')}
   else{show('rule-edit',i,{draft:view.draft,version:s.strategies[i].version});notify('Check the values and review the current version.')}
   return;
 }
 if(a==='flatten-review'||a==='flatten-submit'){
   const k=view.id, plan=Desk.flattenPreview(s,k);
   if(a==='flatten-submit'&&view.type==='flatten'&&Desk.confirmFlatten(s,view.plan)){
     save();render();show('position',k);return;
   }
   if(plan)show('flatten',k,{plan});else show('position',k);
   if(a==='flatten-submit')notify('Position or working orders changed. Review the latest position.');
   return;
 }
 if(a==='flatten-back'){show('position',view.id);return}
 if(a==='close'){close();return}
 if(a==='history'){selectPage('Activity');return}
 if(a.startsWith('manage')){show('strategy',Number(a.slice(6)));return}
 if(['alerts','risk','limits','account','exposure','valuation','health','desk','performance'].includes(a)){show(a);return}
 if(a==='ack'){s.acknowledged=true;Desk.log(s,'Projected exposure warning acknowledged by JD');notify('Alert acknowledged');}
 if(a==='pause'||a==='resume'){if(Desk.command(s,a,view.id))notify('Command requested');}
 if(a==='cancel'){show('confirm',view.id,{action:'cancel'});return}
 if(a==='reset-confirm'){show('confirm',0,{action:'reset'});return}
 if(a==='back'){show(({cancel:'strategy',max:'strategy',limit:'limits',reset:'desk'})[view.action],view.id);return}
 if(a==='confirm'){
 const {action,id,value}=view;
 if(action==='reset'&&replay){s=newAccount();range='Session';tab='Fills';close();selectPage('Overview');notify('Initial scenario restored')}
 if(action==='cancel'){Desk.command(s,'cancel',id);show('strategy',id)}
 if(action==='max'){s.strategies[id].max=value;s.strategies[id].version++;Desk.log(s,Desk.names[id]+' · maximum new order value set to '+usd(value));show('strategy',id);notify('Strategy configuration deployed')}
 if(action==='limit'){s.limit=value;s.acknowledged=false;Desk.log(s,'Account gross exposure limit set to '+usd(value));show('limits');notify('Account limit updated')}
 }
 save();render();detail();
}
document.addEventListener('click',e=>{
 const b=e.target.closest('[data-action],[data-nav],[data-tab],[data-range],[data-row]');if(!b)return;
 if(b.dataset.action)act(b.dataset.action);if(b.dataset.nav)selectPage(b.dataset.nav);
 if(b.dataset.tab){tab=b.dataset.tab;hold=null;table()}
 if(b.dataset.range){range=b.dataset.range;chartPoint=null;chart()}
 if(b.dataset.row)row(b.dataset.row);
});
document.addEventListener('change',e=>{
 if(e.target.matches('#rule-editor [name=trigger]')){
   const hidden=e.target.value==='always';
   $('threshold-field').hidden=hidden;
   $('threshold-field').querySelector('input').disabled=hidden;
 }
});
document.addEventListener('submit',e=>{
 const form=e.target;
 if(form.id==='rule-editor'){
   e.preventDefault();
   const draft=Object.fromEntries(new FormData(form));
   draft.threshold??=0;
   for(const k of Object.keys(draft))if(k!=='trigger')draft[k]=Number(draft[k]);
   show('rule-preview',view.id,{draft,version:view.version});return;
 }
 if(!form.matches('[data-setting]'))return;
 e.preventDefault();const input=form.querySelector('input');if(!input.reportValidity())return;
 show('confirm',view.id??0,{action:form.dataset.setting,value:input.valueAsNumber});
});
document.addEventListener('keydown',e=>{if(e.key==='Enter'&&e.target.matches('tr[data-row],g[data-row]'))row(e.target.dataset.row)});
$('drawer').addEventListener('close',()=>{view=null});
$('drawer').addEventListener('click',e=>{if(e.target===$('drawer')&&e.clientX<$('drawer').getBoundingClientRect().left)close()});
$('chart').addEventListener('pointermove',e=>{const b=$('chart').getBoundingClientRect();chartPoint=Math.min(1,Math.max(0,(e.clientX-b.left-43)/(b.width-52)));chart()});
$('chart').addEventListener('pointerleave',()=>{chartPoint=null;chart()});
$('chart').addEventListener('keydown',e=>{if(['ArrowLeft','ArrowRight'].includes(e.key)){e.preventDefault();chartPoint=Math.min(1,Math.max(0,(chartPoint??1)+(e.key==='ArrowLeft'?-.02:.02)));chart()}});
$('table').addEventListener('pointerenter',()=>{if(replay&&tab==='Fills')hold=s.fills.slice()});$('table').addEventListener('pointerleave',()=>{hold=null});
$('account').innerHTML=icon('account')+'Paper Alpha '+icon('chev');$('bell').innerHTML=icon('bell');$('riskicon').innerHTML=icon('shield');
if (replay) $('session-mode').textContent='Incident replay';
else if (location.protocol!=='file:') pollEquities();
render();window.addEventListener('resize',()=>{if(page==='Overview')chart()});
updateEasternClocks();
setInterval(updateEasternClocks, 1000);
setInterval(()=>{const pending=!!s.cmd,prior=Desk.severity(s);Desk.advance(s,Date.now(),marketQuotes);if(Desk.severity(s)!==prior)s.acknowledged=false;save();
 const focus=document.activeElement, selector=focus?.dataset?.row?'[data-row="'+focus.dataset.row+'"]':null;
 render(s.now);if(selector&&!document.contains(focus))document.querySelector(selector)?.focus({preventScroll:true});
 if(view&&['strategy','risk','limits','account','alerts','exposure','valuation','quote','health','position','performance','order'].includes(view.type)&&(pending||view.type==='position'||view.type==='order'||!$('detail').contains(document.activeElement)&&!Array.from($('detail').querySelectorAll('input')).some(n=>n.value!==n.defaultValue))){
   const focusedRow=$('detail').contains(focus)?focus.dataset.row:null;
   detail();
   if(focusedRow)$('detail').querySelector('[data-row="'+focusedRow+'"]')?.focus({preventScroll:true});
 }
},2000);
