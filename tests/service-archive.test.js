'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const loadModule = require('./load.js');

function service() {
  const source = fs.readFileSync(path.join(__dirname, '..', 'Service.qml'), 'utf8');
  const written = [];
  const c = vm.createContext({ Model: loadModule('Model.js'), JSON, Number, String });
  c.root = c;
  for (const name of ['request', 'cancel', 'releasePending', 'handleLine']) {
    const match = source.match(new RegExp('^  function ' + name + '\\([^]*?^  }', 'm'));
    vm.runInContext(match[0], c);
  }
  Object.assign(c, {
    _nextId: 1, _pending: {}, _queue: [], helperGaveUp: false, helperReady: true, helperError: '',
    helper: { running: true, write: (line) => written.push(JSON.parse(line)) },
    ensureHelper() {},
  });
  return { c, written };
}

test('a cancelled archive change still delivers its real result', () => {
  const { c, written } = service();
  const seen = [];
  const id = c.request({ op: 'sevenzip', action: 'move' }, { keepOnCancel: true, onDone: (m) => seen.push(m) });
  c.cancel(id);
  assert.deepEqual(written[1], { op: 'cancel', target: id, id: 2 });
  c.handleLine(JSON.stringify({ id, t: 'done', sourceRetained: true }));
  assert.equal(seen.length, 1);
  assert.equal(seen[0].sourceRetained, true);
  assert.equal(c._pending[id], undefined, 'released once it settles');
});

test('other cancelled requests are forgotten at once', () => {
  const { c } = service();
  const seen = [];
  const id = c.request({ op: 'sevenzip', action: 'list' }, { onDone: (m) => seen.push(m) });
  c.cancel(id);
  assert.equal(c._pending[id], undefined);
  c.handleLine(JSON.stringify({ id, t: 'done' }));
  assert.equal(seen.length, 0);
});
