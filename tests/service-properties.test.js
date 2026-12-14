'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'Service.qml'), 'utf8');

function service() {
  const requests = [];
  const c = vm.createContext({
    transfers: [], _queue: [], _pending: {}, helperRestarts: 0, helperRestartLimit: 5, helperReady: true,
    helperGaveUp: false, helperError: '', _bookmarkReadPending: false, _bookmarkWritePending: false,
    _bookmarkGeneration: 0, _bookmarkWatchId: 0, bookmarksLoaded: true, bookmarksError: '',
    _thumbWaiting: {}, _trashWatches: {}, _transferOwners: {}, _drivesPending: false,
    helperStable: { stop() {} }, restartTimer: { restart() {} }
  });
  c.root = c;
  c.transferActive = () => false;
  for (const name of ['handleHelperExit', 'statPaths']) {
    const match = source.match(new RegExp('^  function ' + name + '\\([^]*?^  }', 'm'));
    vm.runInContext(match[0], c);
  }
  c.request = (payload, handlers) => { requests.push({ payload, handlers }); return requests.length; };
  return { c, requests };
}

test('a stopped helper fails every request it never answered', () => {
  const { c } = service();
  const failures = [];
  c._pending = {
    4: { _op: 'chmod', onError: m => failures.push(m) },
    5: { _op: 'watch' },
    6: { _op: 'stat', onError: () => { throw new Error('gone'); } },
    7: { _op: 'chown', onError: m => failures.push(m) }
  };
  c.handleHelperExit();
  assert.deepEqual(failures.map(m => [m.id, m.t, m.code, m.message]), [
    [4, 'error', 'EHELPER', 'The file helper stopped'],
    [7, 'error', 'EHELPER', 'The file helper stopped']
  ]);
  assert.deepEqual(Object.keys(c._pending), []);
});

test('details asked for by Properties report a stopped helper', () => {
  const { c, requests } = service();
  const failures = [];
  c.statPaths(['/a'], () => {}, true, m => failures.push(m.code));
  assert.equal(requests[0].payload.pin, true);
  requests[0].handlers.onError({ code: 'EHELPER' });
  assert.deepEqual(failures, ['EHELPER']);
});
