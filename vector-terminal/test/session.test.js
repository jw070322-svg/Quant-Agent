'use strict';

// Offline fixtures only. Set VECTOR_TEST_DIST=1 to exercise the copied assets.
const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const folder = process.env.VECTOR_TEST_DIST === '1' ? 'dist' : 'src';
const read = file => readFileSync(path.join(__dirname, '..', folder, file), 'utf8');
const sim = read('sim.js'), app = read('app.js');
const Desk = vm.runInNewContext(sim + '\nDesk');
new vm.Script(app);

// Independent ET fixtures from the published US schedules, including observed days.
const closed = new Set([
  '2026-01-01','2026-01-19','2026-02-16','2026-04-03','2026-05-25',
  '2026-06-19','2026-07-03','2026-09-07','2026-11-26','2026-12-25',
  '2027-01-01','2027-01-18','2027-02-15','2027-03-26','2027-05-31',
  '2027-06-18','2027-07-05','2027-09-06','2027-11-25','2027-12-24',
]);
const early = new Set(['2026-11-27','2026-12-24','2027-11-26']);
function quote(day, short = early.has(day)) {
  const summer = (day >= '2026-03-08' && day < '2026-11-01') ||
                 (day >= '2027-03-14' && day < '2027-11-07');
  const opening = Date.parse(day + (summer ? 'T13:30Z' : 'T14:30Z')) / 1000;
  return {symbol:'NVDA', price:100, timestamp:opening, opening, closing:opening + (short ? 12600 : 23400)};
}
function statusAt(q, ms) {
  return Desk.quoteStatus({...q,timestamp:Math.floor(ms/1000)},ms);
}

test('all 730 ET dates, including weekends, observed holidays, DST and exact boundaries', () => {
  assert.equal(Desk.calendar.from,'2026-01-01');
  assert.equal(Desk.calendar.through,'2027-12-31');
  for (const year of [2026,2027]) {
    let sessions = 0, short = 0;
    for (let ms = Date.UTC(year,0,1); ms < Date.UTC(year+1,0,1); ms += 86400000) {
      const day = new Date(ms).toISOString().slice(0,10);
      const q = quote(day), open = q.opening*1000, end = q.closing*1000;
      if ([0,6].includes(new Date(ms).getUTCDay()) || closed.has(day)) {
        assert.equal(statusAt(q,open),'Market closed',day);
        assert.equal(statusAt(q,end-1),'Market closed',day);
        continue;
      }
      sessions++;
      assert.equal(statusAt(q,open-1),'Market closed',day);
      assert.equal(statusAt(q,open),'Recent',day);
      assert.equal(statusAt(q,end-1),'Recent',day);
      assert.equal(statusAt(q,end),'Market closed',day);
      assert.equal(statusAt(q,end+1),'Market closed',day);
      if (early.has(day)) {
        short++;
        const wrong = quote(day,false);
        assert.equal(statusAt(wrong,open),'Session unknown',day);
        assert.equal(statusAt(wrong,end),'Market closed',day);
        assert.equal(statusAt(wrong,end+1),'Market closed',day);
      }
    }
    assert.equal(sessions,251);
    assert.equal(short,year === 2026 ? 2 : 1);
  }
});

test('clock, quote age and exchange date must agree even on a normal day', () => {
  const q = quote('2026-12-04'), now = q.opening*1000;
  assert.equal(Desk.quoteStatus(q,now+120000),'Recent');
  assert.equal(Desk.quoteStatus(q,now+120001),'Stale');
  assert.equal(Desk.quoteStatus(q,now-1),'Check clock');
  assert.equal(Desk.quoteStatus(q,NaN),'Check clock');
  assert.equal(Desk.quoteStatus({...q,timestamp:q.opening-1},now),'Stale');
  for (const patch of [{opening:null},{opening:q.opening-86400},{closing:q.closing+86400},
      {closing:Infinity},{timestamp:now},{price:0},{price:NaN},{timestamp:undefined},{error:'Unavailable'}])
    assert.notEqual(Desk.quoteStatus({...q,...patch},now),'Recent');
  for (const day of ['2025-12-31','2028-01-03']) {
    const other = quote(day);
    assert.equal(statusAt(other,other.opening*1000),'Session unknown');
  }
});

test('the poll rejects future timestamps on receipt, before parsing or later ticks', async () => {
  const q = quote('2027-01-04'), open = q.opening*1000;
  const start = app.indexOf('const receivedAt = Date.now()'), end = app.indexOf('} catch',start);
  assert.ok(start >= 0 && end > start);
  let tick = open-1;
  const response = {async json(){tick = open+1000; return [q];}};
  const snapshot = await vm.runInNewContext('(async()=>{let marketQuotes; '+
    app.slice(start,end)+'return marketQuotes;})()', {Desk,response,Date:{now:()=>tick}});
  assert.equal(snapshot.length,0);
  assert.equal(Desk.quotesAtReceipt([q],tick).length,1);
  assert.equal(Desk.quotesAtReceipt([q],NaN).length,0);
  assert.equal(Desk.quotesAtReceipt([null,{},q],open).length,1);
});

function display(now, rows=[], replay=false, mark=null) {
  const start = app.indexOf('function quotes(now)'), end = app.indexOf('function chart()',start);
  assert.ok(start >= 0 && end > start);
  const elements = {};
  const positions = Desk.symbols.map(symbol=>({symbol,price:mark ? 100 : null,quoteTime:mark}));
  vm.runInNewContext(app.slice(start,end)+'\nquotes(now);', {
    now,Desk,replay,marketQuotes:rows,s:{positions},location:{protocol:'http:'},
    $:id=>elements[id] ??= {},fmt:String,eventTime:String,
  });
  return elements;
}

test('warning remains visible without quotes, expired calendar blocks after last close', () => {
  const q = quote('2027-12-31'), end = q.closing*1000;
  const jan = display(Date.parse('2027-01-05T15:00Z'));
  assert.equal(jan.feedlabel.title,Desk.calendar.version+' through 2027-12-31 ET');
  assert.doesNotMatch(jan.feedlabel.textContent,/expired|blocked/i);
  assert.match(display(Date.parse('2027-12-01T05:00Z')).feedlabel.textContent,/Review calendar/);
  assert.match(display(end-1).feedlabel.textContent,/2027-12-31 16:00 ET/);
  for (const clock of [end,Date.parse('2028-01-03T14:30Z')])
    assert.match(display(clock).feedlabel.textContent,/expired.*Paper fills blocked/);
  assert.equal(display(end,[],true).feedlabel.textContent,'Incident replay');
  const old = display(end,[q],false,q.opening*1000);
  assert.match(old.tickers.innerHTML,/Market closed.*Last mark/);
  assert.equal(old['chart-status'].hidden,true);
});

// Exercise the real advance/canTrade path. Replace fill before loading the desk
// so no order, portfolio or storage is written by an execution.
function probe() {
  const start = sim.indexOf('function fill(s,o,q){'), end = sim.indexOf('function command(',start);
  assert.ok(start >= 0 && end > start);
  const attempts = [];
  const code = sim.slice(0,start)+'function fill(s,o){attempts.push(o.side);}\n'+sim.slice(end);
  const desk = vm.runInNewContext(code+'\nDesk',{attempts});
  const position = {symbol:'NVDA',qty:20,price:90,strategy:0};
  const state = {live:true,positions:[position],pnl:0,ticks:0,seq:0,liveSequence:0,history:[],
    strategies:[{state:'Running',max:10000}],orders:[],fills:Object.freeze([]),audit:[]};
  return {desk,state,position,attempts};
}

test('invalid marks never corrupt P&L, valid closed or stale marks update valuation only', () => {
  for (const day of ['2026-12-25','2027-01-01','2028-01-03','2026-12-04']) {
    const {desk,state,position,attempts} = probe();
    const q = quote(day), now = q.opening*1000;
    for (const rows of [[],[{symbol:q.symbol,error:'Unavailable'}],[{...q,price:NaN}],
        [{...q,timestamp:q.timestamp+1}],[{...q,timestamp:undefined}]]) {
      desk.advance(state,now,rows);
      assert.equal(state.pnl,0);
      assert.equal(position.price,90);
      assert.equal(position.quoteTime,undefined);
    }
    desk.advance(state,day==='2026-12-04' ? now+120001 : now,[q]);
    assert.equal(state.pnl,200);
    assert.equal(position.quoteTime,now);
    assert.equal(attempts.length,0);
  }
});

test('duplicates and older quotes cannot change the mark or trigger another execution', () => {
  const {desk,state,position,attempts} = probe();
  const q = quote('2027-01-04'), now = q.opening*1000;
  desk.advance(state,now,[q]);
  assert.deepEqual(attempts,['SELL']);
  for (const offset of [0,-1]) {
    state.liveSequence = 0;
    desk.advance(state,now+2000,[{...q,timestamp:q.timestamp+offset,price:123}]);
    assert.equal(position.price,100);
    assert.equal(attempts.length,1);
  }
  assert.match(display(now+2000,[q],false,now+1000).tickers.innerHTML,/Stale.*Last mark/);
});

for (const route of ['inventory','rule','cancel','flatten']) {
  test(route+' requires a verified current session, including long and short exits', () => {
    const eve = quote('2026-12-24'), close = eve.closing*1000;
    const jan = quote('2027-01-04');
    const cases = [
      [eve,close-1,true], [eve,close,false], [quote('2026-12-24',false),close,false],
      [quote('2026-12-25'),null,false], [quote('2027-01-01'),null,false],
      [quote('2027-01-02'),null,false], [jan,null,true], [jan,jan.opening*1000+121000,false],
      [quote('2027-11-26',false),Date.parse('2027-11-26T18:00Z'),false],
      [quote('2027-12-24'),null,false], [quote('2028-01-03'),null,false],
    ];
    for (const qty of [20,-20]) for (const [q,clock,allow] of cases) {
      const {desk,state,position,attempts} = probe();
      position.qty = qty;
      const side = qty>0 ? 'SELL' : 'BUY';
      if (route==='rule') Object.assign(state.strategies[0],{rule:{interval:2,target:0},nextEval:0});
      if (route==='cancel' || route==='flatten') {
        state.orders.push({k:0,id:'mock',strategy:0,flattenId:'fixture',state:'Working',side,qty:20,filled:0});
        if (route==='cancel') state.cmd={action:'cancel',i:0,step:0};
      }
      const now = clock ?? q.opening*1000;
      const timestamp = (clock === close || clock === close-1) ? eve.closing-1 : q.timestamp;
      desk.advance(state,now,[{...q,timestamp}]);
      assert.deepEqual(attempts,allow ? [side] : [],new Date(now).toISOString());
      assert.equal(position.qty,qty);
    }
  });
}
