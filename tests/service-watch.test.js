'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function service() {
  const source = fs.readFileSync(path.join(__dirname, '..', 'Service.qml'), 'utf8');
  const sent = [];
  const released = [];
  const c = vm.createContext({});
  c.root = c;
  const match = source.match(/^  function unwatch\([^]*?^  }/m);
  vm.runInContext(match[0], c);
  c.releasePending = id => released.push(id);
  c.sendOneWay = payload => sent.push(payload);
  return { c, sent, released };
}

test('a pane stops only its own watch', () => {
  const { c, sent, released } = service();
  c.unwatch(7, '/home/me/Shared');
  assert.deepEqual(released, [7]);
  assert.deepEqual(JSON.parse(JSON.stringify(sent)), [{ op: 'unwatch', target: 7 }]);
});

test('nothing is sent without a watch', () => {
  const { c, sent } = service();
  c.unwatch(0, '/home/me/Shared');
  assert.deepEqual(sent, []);
});
