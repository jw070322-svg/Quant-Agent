const test = require('node:test');
const assert = require('node:assert/strict');
const Desk = require('../src/sim.js');

for (const [symbol, index, side] of [['NVDA', 0, 'SELL'], ['AMZN', 3, 'BUY']]) {
  test(symbol + ' preview, partial execution, reload and reconciliation', () => {
    let s = Desk.create();
    const initial = structuredClone(s);
    const plan = Desk.flattenPreview(s, index);
    assert.deepEqual(s, initial);
    assert.equal(plan.side, side);
    assert.equal(plan.sizes.reduce((sum, q) => sum + q, 0), Math.abs(plan.qty));
    assert.ok(Desk.confirmFlatten(s, plan));
    assert.equal(s.positions[index].qty, plan.qty);
    assert.equal(Desk.confirmFlatten(s, plan), false);
    for (const order of initial.orders) {
      const state = s.orders.find(o => o.id === order.id).state;
      assert.equal(state, order.k === index ? 'Canceled' : order.state);
    }
    for (let tick = 0; tick < 9; tick++) {
      const before = Math.abs(s.positions[index].qty);
      Desk.advance(s);
      const p = s.positions[index];
      assert.ok(Math.abs(p.qty) < before);
      assert.ok(!p.qty || Math.sign(p.qty) === Math.sign(plan.qty));
      const remaining = Desk.open(s).filter(o => o.k === index).reduce((sum,o) => sum + o.qty - o.filled, 0);
      assert.equal(remaining, Math.abs(p.qty));
      assert.equal(Desk.gross(s), s.positions.reduce((sum,p) => sum + Math.abs(p.qty*p.price), 0));
      if (tick === 2) s = JSON.parse(JSON.stringify(s));
    }
    assert.equal(s.positions[index].qty, 0);
    assert.equal(Desk.flattenPreview(s, index), null);
    assert.equal(s.orders.filter(o => o.flattenId && o.state === 'Filled').length, 3);
    assert.match(s.audit[0].message, /flat/);
  });
}

test('a stale preview requires another confirmation', () => {
  const s = Desk.create();
  const plan = Desk.flattenPreview(s, 0);
  Desk.command(s, 'cancel', 0);
  Desk.advance(s);
  Desk.advance(s);
  assert.equal(Desk.confirmFlatten(s, plan), false);
  const updated = Desk.flattenPreview(s, 0);
  assert.equal(updated.qty, plan.qty + 25);
  assert.deepEqual(updated.cancel, []);
  assert.ok(Desk.confirmFlatten(s, updated));
});

test('interrupted closing orders can be retried for only the residual', () => {
  const s = Desk.create(), index = 3;
  Desk.confirmFlatten(s, Desk.flattenPreview(s, index));
  Desk.advance(s);
  assert.ok(Desk.command(s, 'cancel', s.positions[index].strategy));
  Desk.advance(s);
  Desk.advance(s);
  const remaining = Desk.flattenPreview(s, index);
  assert.equal(remaining.qty, s.positions[index].qty);
  assert.ok(Math.abs(remaining.qty) < 7500);
  assert.ok(Desk.confirmFlatten(s, remaining));
  for (let n = 0; n < 9; n++) Desk.advance(s);
  assert.equal(s.positions[index].qty, 0);
});

test('canceling one flatten reconciles its late fill and leaves its sibling running', () => {
  let s=Desk.create();
  for(const k of [0,1]) assert.ok(Desk.confirmFlatten(s,Desk.flattenPreview(s,k)));
  Desk.advance(s);
  const before=s.positions[0].qty, batch=s.positions[0].flattenId;
  assert.ok(Desk.cancelFlatten(s,0,batch));
  assert.equal(Desk.cancelFlatten(s,0,batch),false);
  assert.equal(Desk.flattenPreview(s,0),null);
  s=JSON.parse(JSON.stringify(s));
  Desk.advance(s);
  assert.equal(s.positions[0].qty,before-25);
  assert.ok(Desk.open(s).some(o=>o.k===1&&o.state==='Partially filled'));
  Desk.advance(s);
  assert.equal(Desk.open(s).filter(o=>o.flattenId===batch).length,0);
  const plan=Desk.flattenPreview(s,0);
  assert.equal(plan.sizes.reduce((sum,q)=>sum+q,0),before-25);
  assert.ok(Desk.confirmFlatten(s,plan));
  assert.equal(Desk.cancelFlatten(s,0,batch),false);
});

test('strategy deployment applies the return condition, target, cadence and both caps', () => {
  const s=Desk.create(),i=1,k=2;
  const rule={...Desk.ruleSettings(s,i),instrument:k,trigger:'above',threshold:100,target:3500,clip:10,max:1000,interval:4};
  assert.ok(Desk.deployRule(s,i,1,rule));
  assert.equal(Desk.deployRule(s,i,1,rule),false);
  Desk.advance(s);Desk.advance(s);
  assert.equal(s.positions[k].qty,4000);
  assert.match(Desk.ruleDecision(s,k,rule).reason,/unmet/);
  assert.ok(Desk.deployRule(s,i,2,{...rule,threshold:-100}));
  Desk.advance(s);
  assert.equal(s.positions[k].qty,4000);
  Desk.advance(s);
  assert.equal(s.positions[k].qty,3998);
  assert.equal(s.fills[0].version,3);
  assert.equal(s.fills[0].side,'SELL');
  assert.equal(Desk.ruleDecision(s,k,{...rule,trigger:'always',max:500000}).qty,10);
  assert.equal(Desk.ruleDecision(s,k,{...rule,trigger:'always',target:3998}).reason,'At target');
  assert.equal(Desk.ruleDecision(s,k,{...rule,trigger:'always',target:5000}).reason,'Gross exposure limit');
  assert.equal(Desk.deployRule(s,i,3,{...rule,instrument:0}),false);
});
