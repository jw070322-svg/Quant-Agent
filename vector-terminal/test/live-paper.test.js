'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const Desk = require('../src/sim.js');

const now = Date.parse('2026-12-04T15:30:00Z');
const opening = Date.parse('2026-12-04T14:30:00Z') / 1000;
const closing = Date.parse('2026-12-04T21:00:00Z') / 1000;

function quotes(time, price = 100) {
  return Desk.symbols.map(symbol=>({symbol, price, timestamp:time/1000, opening, closing, previousClose:price-1}));
}

test('fresh Yahoo quotes drive the chart and execution with separate timestamps', ()=>{
  const s = Desk.createLive(now-1000);
  assert.deepEqual([s.fills.length,s.orders.length,s.history.length], [0,0,0]);
  Desk.advance(s,now,quotes(now-1000));
  const fill = s.fills[0];
  assert.equal(fill.price,100);
  assert.equal(fill.time,now);
  assert.equal(fill.quoteTime,now-1000);
  assert.equal(s.orders[0].time,now);
  assert.equal(s.history[0][0],now);
  const previous = s.pnl;
  const positionValue = s.positions.reduce((sum,p)=>sum+p.qty,0);
  Desk.advance(s,now+13000,quotes(now+12000,101));
  assert.equal(s.history.at(-1)[0],now+13000);
  assert.equal(s.fills[0].price,101);
  assert.equal(s.pnl,previous+positionValue-.003*s.fills[0].qty);
});

test('duplicate, out-of-order, stale, unavailable and closed quotes cannot fill', ()=>{
  const s = Desk.createLive(now);
  Desk.advance(s,now,quotes(now-1000));
  let time = now + 2000;
  for (const snapshot of [quotes(now-1000),quotes(now-2000,99),[],quotes(now+10000,102)]) {
    Desk.advance(s,time,snapshot);
    assert.equal(s.fills.length,1);
    assert.equal(s.history.length,1);
    time += 2000;
  }
  Desk.advance(s,now+140000,quotes(now+1000,102));
  assert.equal(s.fills.length,1);
  assert.equal(s.positions[0].price,102);
  assert.equal(Desk.quoteStatus(quotes(now+1000)[0],now+140000),'Stale');
  const afterClose = closing*1000 + 1000;
  Desk.advance(s,afterClose,quotes(afterClose-2000,103));
  assert.equal(s.fills.length,1);
  assert.equal(Desk.quoteStatus(quotes(afterClose-2000)[0],afterClose),'Market closed');
});

test('flatten and rule execution wait for a fresh quote for the actual symbol', ()=>{
  const s = Desk.createLive(now);
  s.strategies.forEach(st=>{st.state='Paused';});
  Desk.advance(s,now,quotes(now-1000));
  assert(Desk.confirmFlatten(s,Desk.flattenPreview(s,0)));
  Desk.advance(s,now+10000,quotes(now+9000).slice(1));
  assert.equal(s.fills.length,0);
  Desk.advance(s,now+20000,quotes(now+19000,102));
  assert.equal(s.fills.length,1);
  assert.equal(s.fills[0].price,102);
  assert.equal(s.fills[0].k,0);
  assert.equal(s.fills[0].time,now+20000);
  assert.equal(s.orders[0].time,now);
});

test('deployed price thresholds are evaluated on the provider previous close', ()=>{
  const s = Desk.createLive(now);
  s.strategies.slice(1).forEach(st=>{st.state='Paused';});
  const rule = {instrument:0,trigger:'above',threshold:2,target:0,clip:7,interval:2,max:500000};
  assert(Desk.deployRule(s,0,1,rule));
  Desk.advance(s,now+4000,quotes(now+3000));
  assert.equal(s.fills.length,0);
  const next = quotes(now+5000,105).map(q=>({...q,previousClose:100}));
  Desk.advance(s,now+6000,next);
  assert.equal(s.fills[0].qty,7);
  assert.equal(s.fills[0].price,105);
  assert.equal(s.fills[0].time,now+6000);
});
