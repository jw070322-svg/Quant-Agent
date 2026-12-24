/* Paper execution for the Yahoo-driven desk and the incident replay. */
const Desk = (() => {
  const start = Date.UTC(2026, 10, 20, 9, 30);
  const names = ['StatArb US', 'Momentum', 'Mean Reversion'];
  const symbols = ['NVDA', 'AAPL', 'MSFT', 'AMZN', 'META', 'TSLA'];
  const companies = ['NVIDIA', 'Apple', 'Microsoft', 'Amazon', 'Meta Platforms', 'Tesla'];
  const initial = [150, 225, 450, 200, 600, 300];
  const qty = [20000, 8000, 4000, -7500, 3000, -3000];
  const owner = [0, 0, 1, 2, 1, 2];
  const previous = [147.89, 223.41, 451.99, 198.12, 594.5, 302.08];
  const openingNAV = 10000000;
  const startPnl = 24862.40;
  function create() {
    const now = start + 3.25 * 3600000;
    const positions = symbols.map((symbol,i)=>({symbol,qty:qty[i],price:initial[i],avg:initial[i]-(i%3+1)*.19, strategy:owner[i]}));
    const fills = Array.from({length:18},(_,i)=>{
      const k = i % symbols.length, price = initial[k] + (i%7-3)*.07;
      return {id:'F-'+(90218-i),order:'O-'+(64318-i),time:now-i*53000-19000,k,strategy:owner[k],side:i%3===0?'SELL':'BUY',qty:[250,120,80,300,90,150][k],price,benchmark:price+(i%4-2)*.008,reason:['Pair spread crossed entry threshold','Relative strength above target','Price reverted toward session mean'][owner[k]],version:1};
    });
    let history=[],seed=301;
    const anchor=[0,.08,.23,.16,.33,.42,.27,.38,.61,.58,.53,.71,.68,.85,.77,.88,.92,.82,.95,1];
    for(let i=0;i<=195;i++){
      seed=(seed*16807)%2147483647;
      const x=i/195*(anchor.length-1), j=Math.floor(x),f=x-j;
      const y=(anchor[j]*(1-f)+(anchor[j+1]??1)*f)*startPnl;
      history.push([start+i*60000, y+(i===0||i===195?0:(seed/2147483647-.5)*1650)]);
    }
    return {schema:1,now,positions,fills,history,pnl:startPnl,limit:12000000,seq:91000,ticks:0, acknowledged:false,
      strategies:names.map(name=>({name,state:'Running',max:500000,version:1})),
      orders:[0,1,0].map((k,i)=>({id:'O-'+(71001+i),k,strategy:0,qty:[4000,2400,3000][i],filled:0,side:'BUY',state:'Working',time:now-55000+i*1000})),audit:[],cmd:null};
  }
  function createLive(now) {
    const s = create();
    Object.assign(s, {live:true, now, pnl:0, liveSequence:0, history:[], fills:[], orders:[]});
    for (const p of s.positions) {
      p.price = null;
      p.avg = null;
    }
    return s;
  }
  // Core US equity sessions only. Reviewed 2026-12-23 ET against both schedules:
  // https://www.nyse.com/trade/hours-calendars
  // https://www.nasdaq.com/market-activity/stock-market-holiday-schedule
  // https://www.nasdaqtrader.com/TraderNews.aspx?id=UTP2026-37
  // Reconcile revised dates and exceptions manually before extending coverage.
  // Update the version, last session, warning and independent test fixtures together.
  const calendar = Object.freeze({
    version:'US-RTH-2026-27.1', reviewedET:'2026-12-23',
    from:'2026-01-01', through:'2027-12-31', warnFrom:'2027-12-01',
  });
  const closedDates = new Set([
    '2026-01-01','2026-01-19','2026-02-16','2026-04-03','2026-05-25',
    '2026-06-19','2026-07-03','2026-09-07','2026-11-26','2026-12-25',
    '2027-01-01','2027-01-18','2027-02-15','2027-03-26','2027-05-31',
    '2027-06-18','2027-07-05','2027-09-06','2027-11-25','2027-12-24',
  ]);
  const earlyDates = new Set(['2026-11-27','2026-12-24','2027-11-26']);
  const eastern = new Intl.DateTimeFormat('en-US', {
    timeZone:'America/New_York', hourCycle:'h23', weekday:'short',
    year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', second:'2-digit',
  });
  const validClock = ms=>Number.isSafeInteger(ms) && ms > 0 && ms <= 8.64e15;
  const coreOpen = 9 * 3600 + 30 * 60;
  function exchangeSession(now) {
    if (!validClock(now)) return null;
    const p = Object.fromEntries(eastern.formatToParts(now).map(part=>[part.type,part.value]));
    const date = [p.year,p.month,p.day].join('-');
    if (p.year.length !== 4) return null;
    if (date < calendar.from || date > calendar.through) return {date,close:null};
    const closed = p.weekday === 'Sat' || p.weekday === 'Sun' || closedDates.has(date);
    const close = closed ? 0 : (earlyDates.has(date) ? 13 : 16) * 3600;
    const seconds = p.hour * 3600 + p.minute * 60 + Number(p.second);
    return {date,seconds,close};
  }
  function sessionNotice(now) {
    const session = exchangeSession(now);
    if (!session || session.date < calendar.from) return 'Calendar unavailable. Paper fills blocked. Check clock and dates.';
    if (session.date > calendar.through || (session.date === calendar.through && session.seconds >= session.close))
      return 'Calendar expired '+calendar.through+'. Paper fills blocked. Update dates.';
    return session.date >= calendar.warnFrom ? 'Review calendar before '+calendar.through+' 16:00 ET.' : '';
  }
  function quotesAtReceipt(rows, receivedAt) {
    // A future stamp must not become eligible while cached between polls.
    if (!Array.isArray(rows) || !validClock(receivedAt)) return [];
    return rows.filter(q=>q && typeof q.symbol === 'string' &&
      Number.isFinite(q.timestamp) && q.timestamp > 0 && q.timestamp * 1000 <= receivedAt);
  }
  function sessionGuard(quote, now) {
    const session = exchangeSession(now);
    if (!session || session.close === null) return 'Session unknown';
    if (session.seconds < coreOpen || session.seconds >= session.close) return 'Market closed';
    // Use the ET offset at this tick. Both provider bounds must match the
    // exact exchange date and core session, even on early closes and DST weeks.
    const base = Math.floor(now / 1000) - session.seconds;
    if (quote.opening !== base + coreOpen || quote.closing !== base + session.close)
      return 'Session unknown';
    return 'Recent';
  }
  function quoteStatus(quote, now) {
    if (!quote || quote.error || !Number.isFinite(quote.price) || quote.price <= 0 ||
        !Number.isSafeInteger(quote.timestamp) || quote.timestamp <= 0) return 'Unavailable';
    const timestamp = quote.timestamp * 1000;
    if (!validClock(now) || timestamp > now) return 'Check clock';
    if (!Number.isSafeInteger(quote.opening) || !Number.isSafeInteger(quote.closing)) return 'Session unknown';
    const opening = quote.opening * 1000, closing = quote.closing * 1000;
    if (!(opening > 0 && closing > opening)) return 'Session unknown';
    if (now < opening || now >= closing) return 'Market closed';
    if (timestamp < opening || timestamp >= closing || now - timestamp > 120000) return 'Stale';
    // Calendar veto only after invalid prices and future marks have been rejected.
    return sessionGuard(quote, now);
  }
  function applyQuotes(s, quotes) {
    const tradable = new Set();
    let marked = false;
    const bySymbol = new Map(quotes.map(q=>[q.symbol,q]));
    s.positions.forEach((p,k)=>{
      const q = bySymbol.get(p.symbol), status = quoteStatus(q,s.now);
      if (status === 'Unavailable' || status === 'Check clock') return;
      const timestamp = q.timestamp * 1000;
      if (timestamp <= (p.quoteTime ?? 0)) return;
      if (p.price === null) p.avg = q.price;
      else s.pnl += p.qty * (q.price - p.price);
      p.price = q.price;
      p.quoteTime = timestamp;
      p.previousClose = q.previousClose;
      marked = true;
      if (status === 'Recent') tradable.add(k);
    });
    return {marked, tradable};
  }
  function gross(s){return s.positions.reduce((a,p)=>a+Math.abs(p.qty*p.price),0)}
  function net(s){return s.positions.reduce((a,p)=>a+p.qty*p.price,0)}
  function open(s,i){return s.orders.filter(o=>(i===undefined||o.strategy===i)&&['Working','Cancel pending','Partially filled'].includes(o.state))}
  function projected(s){return s.positions.reduce((a,p,k)=>{
    const delta=open(s).filter(o=>o.k===k).reduce((q,o)=>q+(o.side==='BUY'?1:-1)*(o.qty-o.filled),0);
    return a+Math.abs((p.qty+delta)*p.price);
  },0)}
  function log(s,message){s.audit.unshift({id:++s.seq,time:s.now,message});s.audit.length=Math.min(160,s.audit.length)}
  function flattenPreview(s,k){
    const p=s.positions[k];
    if(!p || !p.qty || !p.price || p.cancelFlattenTick!=null) return null;
    const working=open(s,p.strategy).filter(o=>o.k===k);
    if(working.some(o=>o.flattenId) || s.cmd?.i===p.strategy) return null;
    const total=Math.abs(p.qty), count=Math.min(3,total);
    const sizes=Array.from({length:count},(_,i)=>Math.floor(total/count)+(i<total%count?1:0));
    return {k,qty:p.qty,side:p.qty>0?'SELL':'BUY',sizes,price:p.price,time:s.now,
      cancel:working.map(o=>({id:o.id,remaining:o.qty-o.filled,side:o.side}))};
  }
  function confirmFlatten(s,preview){
    const plan=flattenPreview(s,preview.k);
    if(!plan || plan.qty!==preview.qty || JSON.stringify(plan.cancel)!==JSON.stringify(preview.cancel)) return false;
    const p=s.positions[plan.k];
    // The paper gateway acknowledges these scoped cancellations before accepting the close.
    for(const item of plan.cancel){
      const order=s.orders.find(o=>o.id===item.id);
      order.state='Canceled';
      log(s,p.symbol+' · canceled '+order.id+' before flatten');
    }
    p.flattenId='C-'+(++s.seq);
    for(const qty of plan.sizes){
      s.orders.push({id:'O-'+(++s.seq),flattenId:p.flattenId,k:plan.k,strategy:p.strategy,qty,filled:0,
        side:plan.side,state:'Working',time:s.now,reason:'Operator confirmed position flatten'});
    }
    log(s,p.symbol+' · flatten confirmed · '+plan.side+' '+Math.abs(p.qty)+' shares · '+p.flattenId);
    return true;
  }
  function advanceFlattenOrders(s, canTrade){
    s.positions.forEach((p,k)=>{
      if(p.cancelFlattenTick==null)return;
      const orders=open(s,p.strategy).filter(o=>o.k===k&&o.flattenId===p.flattenId);
      if(reconcileCancel(s,orders,s.ticks-p.cancelFlattenTick,canTrade)){
        delete p.cancelFlattenTick;
        log(s,p.symbol+' · flatten cancellation reconciled · '+Math.abs(p.qty)+' shares remaining · '+p.flattenId);
      }
    });
    const working=open(s).filter(o=>o.flattenId && o.state!=='Cancel pending');
    const processed=new Set();
    for(const o of working){
      if(processed.has(o.k) || !canTrade(o.k)) continue;
      processed.add(o.k);
      const p=s.positions[o.k];
      const q=Math.min(o.qty-o.filled,Math.ceil(o.qty/3),Math.abs(p.qty));
      if(!q || (o.side==='SELL')!==(p.qty>0)){o.state='Canceled';continue}
      fill(s,o,q);
      if(!p.qty) log(s,p.symbol+' · flat · '+o.flattenId);
    }
  }
  function cancelFlatten(s,k,batch){
    const p=s.positions[k];
    if(!batch||p?.flattenId!==batch||p.cancelFlattenTick!=null)return false;
    const orders=open(s,p.strategy).filter(o=>o.k===k&&o.flattenId===batch);
    if(!orders.length||orders.some(o=>o.state==='Cancel pending'))return false;
    orders.forEach(o=>o.state='Cancel pending');
    p.cancelFlattenTick=s.ticks;
    log(s,p.symbol+' · cancel flatten requested · '+batch);
    return true;
  }
  function reconcileCancel(s,orders,step,canTrade){
    if(step===1&&orders.length&&canTrade(orders[0].k)){
      const o=orders[0];
      fill(s,o,Math.min(25,o.qty-o.filled));
      if(o.filled<o.qty)o.state='Cancel pending';
      log(s,'Fill received during cancellation · '+o.id);
    }
    if(step<2)return false;
    orders.forEach(o=>o.state='Canceled');
    return true;
  }
  function ruleSettings(s,i){
    const st=s.strategies[i];
    return {instrument:-1,trigger:'always',threshold:0,target:0,clip:50,interval:14,...st.rule,max:st.max};
  }
  function deployRule(s,i,version,r){
    const st=s.strategies[i];
    if(!st||st.version!==version||!r)return false;
    const integer=(v,min,max)=>Number.isInteger(v)&&v>=min&&v<=max;
    if(!(r.instrument===-1||owner[r.instrument]===i&&Number.isInteger(r.instrument))||
      !['always','above','below'].includes(r.trigger)||!Number.isFinite(r.threshold)||Math.abs(r.threshold)>1000||
      !integer(r.target,-1000000,1000000)||!integer(r.clip,1,1000000)||!integer(r.max,1,1000000000)||
      !integer(r.interval,2,3600)||r.interval%2)return false;
    const {max,...rule}=r;
    st.max=max;st.rule=rule;st.version++;st.nextEval=s.now+rule.interval*1000;
    log(s,st.name+' · deployed v'+st.version+' · '+(symbols[rule.instrument]||'all assigned symbols')+' · target '+rule.target+' · '+rule.trigger+' '+rule.threshold+'% · clip '+rule.clip+' · cap $'+max+' · every '+rule.interval+'s');
    return true;
  }
  function ruleDecision(s,k,r){
    const p=s.positions[k],delta=r.target-p.qty;
    const move=(p.price/(s.live?p.previousClose:previous[k])-1)*100;
    if (!p.price || s.live && r.trigger!=='always' && !p.previousClose) return {reason:'Waiting for a market quote'};
    if(r.instrument!==-1&&r.instrument!==k)return {reason:'Outside instrument scope'};
    if(s.strategies[p.strategy].state!=='Running')return {reason:'Strategy paused'};
    if(p.cancelFlattenTick!=null||open(s,p.strategy).some(o=>o.k===k))return {reason:'Waiting for working orders'};
    if(r.trigger==='above'&&move<r.threshold||r.trigger==='below'&&move>r.threshold)return {reason:'Return condition unmet'};
    if(!delta)return {reason:'At target'};
    const qty=Math.min(Math.abs(delta),r.clip,Math.floor(r.max/p.price));
    if(!qty)return {reason:'Order cap below one share'};
    const change=Math.sign(delta)*qty;
    const added=(Math.abs(p.qty+change)-Math.abs(p.qty))*p.price;
    if(added>0&&Math.max(projected(s),gross(s))+added>s.limit)return {reason:'Gross exposure limit'};
    return {side:delta>0?'BUY':'SELL',qty,reason:'Move toward target '+r.target+' shares'};
  }
  function evaluateRules(s, canTrade){
    s.strategies.forEach((st,i)=>{
      if(!st.rule||st.state!=='Running'||s.now<st.nextEval)return;
      const r=ruleSettings(s,i);
      if(s.live&&!s.positions.some((p,k)=>p.strategy===i&&(r.instrument===-1||r.instrument===k)&&canTrade(k)))return;
      st.nextEval=s.now+st.rule.interval*1000;
      s.positions.forEach((p,k)=>{
        if(p.strategy!==i||!canTrade(k))return;
        const d=ruleDecision(s,k,r);
        if(d.qty)fill(s,{id:'O-'+(++s.seq),k,strategy:i,qty:d.qty,filled:0,side:d.side,reason:d.reason},d.qty);
      });
    });
  }
  function fill(s,o,q){
    const p=s.positions[o.k],price=p.price, change=o.side==='BUY'?q:-q;
    if(Math.sign(change)===Math.sign(p.qty)||!p.qty)p.avg=(Math.abs(p.qty)*p.avg+q*price)/(Math.abs(p.qty)+q);
    else if(q>Math.abs(p.qty))p.avg=price;
    p.qty+=change;if(!p.qty)p.avg=0;
    o.filled+=q;o.state=o.filled===o.qty?'Filled':'Partially filled';
    if (s.live && !s.orders.includes(o)) {
      o.time = s.now;
      s.orders.push(o);
      if (s.orders.length > 160) {
        const settled = s.orders.findIndex(order=>['Filled','Canceled'].includes(order.state));
        if (settled >= 0) s.orders.splice(settled,1);
      }
    }
    s.pnl-=.003*q;
    s.fills.unshift({id:'F-'+(++s.seq),order:o.id,time:s.now,k:o.k,strategy:o.strategy,side:o.side,qty:q,price,benchmark:s.live?price:price*(o.side==='BUY'?.99994:1.00006),quoteTime:p.quoteTime,reason:o.reason||'Pair spread crossed entry threshold',version:s.strategies[o.strategy].version});
    s.fills.length=Math.min(160,s.fills.length);
  }
  function command(s,action,i){
    if(s.cmd)return false;
    const st=s.strategies[i];if(!st)return false;
    if(action==='cancel'){
      const os=open(s,i).filter(o=>o.state!=='Cancel pending');if(!os.length)return false;
      os.forEach(o=>o.state='Cancel pending');
      s.cmd={action,i,step:0,orderIds:os.map(o=>o.id)};
    }else if(action==='pause'&&st.state==='Running')st.state='Pausing';
    else if(action==='resume'&&st.state==='Paused')st.state='Resuming';
    else return false;
    s.cmd??={action,i,step:0}; log(s,st.name+' · '+action+' requested');return true;
  }
  function advance(s, now, quotes = []){
    s.now = s.live ? now : s.now + 2000;
    s.ticks++;
    const {marked, tradable} = s.live ? applyQuotes(s, quotes) : {};
    const ready = !s.live || s.positions.every(p=>p.price !== null);
    const canTrade = k=>!s.live || ready && tradable.has(k) &&
      !s.fills.some(f=>f.k===k && f.quoteTime===s.positions[k].quoteTime);
    const priorFill = s.fills[0];
    if(!s.live)s.positions.forEach(p=>{const old=p.price;p.price=Math.max(1,Math.round(old*(1+(Math.random()-.5)*.00007)*100)/100);s.pnl+=p.qty*(p.price-old)});
    if(s.cmd){
      const c=s.cmd;c.step++;
      if(c.action==='cancel'){
        const os=open(s,c.i).filter(o=>!c.orderIds||c.orderIds.includes(o.id));
        if(reconcileCancel(s,os,c.step,canTrade)){log(s,'Cancellation reconciled · '+names[c.i]);s.cmd=null}
      }else{s.strategies[c.i].state=c.action==='pause'?'Paused':'Running';log(s,names[c.i]+' · '+s.strategies[c.i].state);s.cmd=null}
    }else if(s.live ? tradable.size > 0 : s.ticks%7===0){
      const k=s.live ? s.liveSequence++ % symbols.length : (s.ticks/7|0)%symbols.length;
      const i=owner[k],p=s.positions[k];
      if(canTrade(k)&&!s.strategies[i].rule&&s.strategies[i].state==='Running'&&!open(s,i).some(o=>o.k===k&&o.flattenId)){
        const q=Math.min(Math.floor(s.strategies[i].max/p.price),20+(s.ticks%80),Math.abs(p.qty));
        if(q>0){const o={id:'O-'+(++s.seq),k,strategy:i,qty:q,filled:0,side:p.qty>0?'SELL':'BUY',state:'Working',time:s.now,reason:'Reduce inventory toward strategy target'};
        fill(s,o,q)}
      }
    }
    evaluateRules(s,canTrade);
    advanceFlattenOrders(s,canTrade);
    if (s.live ? ready && (marked || priorFill !== s.fills[0]) : s.ticks%5===0) {
      if (s.history.at(-1)?.[0] === s.now) s.history[s.history.length-1][1] = s.pnl;
      else s.history.push([s.now,s.pnl]);
      if (s.history.length > 2400) s.history.shift();
    }
  }
  function severity(s){return gross(s)>s.limit?'breach':projected(s)>s.limit?'warning':'clear'}
  return {create,createLive,calendar,sessionNotice,quotesAtReceipt,quoteStatus,advance,command,flattenPreview,confirmFlatten,cancelFlatten,ruleSettings,deployRule,ruleDecision,gross,net,open,projected,log,severity,start,names,symbols,companies,previous,openingNAV};
})();
if(typeof module!=='undefined')module.exports=Desk;
