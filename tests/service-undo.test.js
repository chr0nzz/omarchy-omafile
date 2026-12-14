'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const Model = require('./load.js')('Model.js');

function service() {
  const source = fs.readFileSync(path.join(__dirname, '..', 'Service.qml'), 'utf8');
  const requests = [];
  const c = vm.createContext({ Model, undoStack: [], redoStack: [], transfers: [], _transferOwners: {} });
  c.root = c;
  for (const name of ['beginTransfer', 'transferOwner', 'createdPairs', 'createdPaths', 'okPaths', 'trashNames',
    'moveBack', 'applyReverse', 'applyForward', 'recordUndo', 'makeLink', 'recordTransferUndo', 'cancel',
    'cancelTransfer', 'trashPaths', 'trashItemsFor', 'restoreFromTrash', 'applyTrashSummary']) {
    const match = source.match(new RegExp('^  function ' + name + '\\([^]*?^  }', 'm'));
    vm.runInContext(match[0], c);
  }
  c.request = (payload, handlers) => { requests.push({ payload, handlers }); return requests.length; };
  c.updateTransfer = () => {};
  c.trimTransferHistory = () => {};
  c.refreshTrash = () => {};
  c.released = [];
  c.releasePending = id => c.released.push(id);
  c.trashRoots = [];
  c.trashFilesPath = () => '/home/me/.local/share/Trash/files';
  c.syncTrashWatches = () => {};
  return { c, requests };
}

const usb = { files: '/run/media/me/USB/.Trash-1000/files', dev: '2081', ino: '12' };
const home = { files: '/home/me/.local/share/Trash/files', dev: '64768', ino: '99' };

const plain = value => JSON.parse(JSON.stringify(value));

test('undoing a Keep both copy trashes the new copy, never the original', () => {
  const { c, requests } = service();
  c.beginTransfer('copy', ['/src/a.txt', '/src/b.txt'], '/dest', 'ask', null);
  requests[0].handlers.onDone({ id: 1, copied: 1, skipped: 1, created: [{ source: '/src/a.txt', path: '/dest/a (1).txt' }] });
  const entry = c.undoStack[0];
  assert.deepEqual(plain(entry.sources), ['/src/a.txt'], 'the skipped item is left out');
  c.applyReverse(entry, () => {}, () => {});
  assert.deepEqual(plain(requests[1].payload), { op: 'trash', paths: ['/dest/a (1).txt'] });
});

test('a merged or fully skipped transfer records nothing to undo', () => {
  const { c, requests } = service();
  c.beginTransfer('move', ['/src/dir'], '/dest', 'ask', null);
  requests[0].handlers.onDone({ id: 1, copied: 4, skipped: 0, created: [] });
  assert.equal(c.undoStack.length, 0);
});

test('undoing a move sends each item back to its own folder and redo uses where it landed', () => {
  const { c, requests } = service();
  c.beginTransfer('move', ['/one/a', '/two/b'], '/dest', 'ask', null);
  requests[0].handlers.onDone({ id: 1, copied: 2, created: [{ source: '/one/a', path: '/dest/a' }, { source: '/two/b', path: '/dest/b' }] });
  const entry = c.undoStack[0];
  let done = false;
  c.applyReverse(entry, () => { done = true; }, () => {});
  assert.deepEqual(plain(requests.slice(1).map(r => r.payload)), [
    { op: 'move', sources: ['/dest/a'], dest: '/one', conflict: 'rename' },
    { op: 'move', sources: ['/dest/b'], dest: '/two', conflict: 'rename' }
  ]);
  requests[1].handlers.onDone({ created: [{ source: '/dest/a', path: '/one/a (1)' }] });
  assert.equal(done, false);
  requests[2].handlers.onDone({ created: [{ source: '/dest/b', path: '/two/b' }] });
  assert.equal(done, true);
  c.applyForward(entry, () => {}, () => {});
  assert.deepEqual(plain(requests[3].payload.sources), ['/one/a (1)', '/two/b'], 'redo moves what the undo put back');
});

test('a cancelled move records undo for what it already moved', () => {
  const { c, requests } = service();
  c.beginTransfer('move', ['/src/a', '/src/b'], '/dest', 'ask', null);
  c.cancelTransfer(1);
  assert.deepEqual(plain(requests[1].payload), { op: 'cancel', target: 1 });
  assert.deepEqual(plain(c.released), [], 'the transfer still hears how the cancel ended');
  requests[0].handlers.onError({ id: 1, t: 'error', code: 'ECANCELED', copied: 1,
    created: [{ source: '/src/a', path: '/dest/a' }] });
  assert.equal(c.undoStack.length, 1);
  assert.deepEqual(plain(c.undoStack[0].created), [{ source: '/src/a', path: '/dest/a' }]);
  assert.equal(c.undoStack[0].label, 'Move 1 item');
});

test('a cancelled transfer that finished nothing records no undo', () => {
  const { c, requests } = service();
  c.beginTransfer('copy', ['/src/a'], '/dest', 'ask', null);
  requests[0].handlers.onError({ id: 1, t: 'error', code: 'ECANCELED', created: [] });
  assert.equal(c.undoStack.length, 0);
});

test('undoing a trash restores from the trash folder the item went to', () => {
  const { c, requests } = service();
  c.trashPaths(['/run/media/me/USB/work/report.pdf'], null, null);
  requests[0].handlers.onDone({ results: [{ path: '/run/media/me/USB/work/report.pdf', ok: true, trashinfo: 'report.pdf', trash: usb }] });
  c.applyReverse(c.undoStack[0], () => {}, () => {});
  assert.deepEqual(plain(requests[1].payload), { op: 'restore', items: [Object.assign({ name: 'report.pdf' }, usb)] });
});

test('the trash view restores from the trash folder it shows', () => {
  const { c, requests } = service();
  c.trashRoots = [home, usb];
  c.restoreFromTrash(['/run/media/me/USB/.Trash-1000/files/report.pdf', '/home/me/.local/share/Trash/files/a b'], null, null);
  assert.deepEqual(plain(requests[0].payload), { op: 'restore', items: [
    Object.assign({ name: 'report.pdf' }, usb), Object.assign({ name: 'a b' }, home)] });
});

test('a trash folder not seen yet is looked up before restoring', () => {
  const { c, requests } = service();
  let failed = null;
  c.restoreFromTrash(['/run/media/me/USB/.Trash-1000/files/report.pdf'], null, m => { failed = m; });
  assert.equal(requests[0].payload.op, 'trashinfo');
  requests[0].handlers.onData({ t: 'trash', count: 1, roots: [usb], infoDirs: [] });
  requests[0].handlers.onDone({});
  assert.deepEqual(plain(requests[1].payload.items), [Object.assign({ name: 'report.pdf' }, usb)]);
  c.restoreFromTrash(['/mnt/other/.Trash-1000/files/x'], null, m => { failed = m; });
  requests[2].handlers.onData({ t: 'trash', count: 1, roots: [usb], infoDirs: [] });
  requests[2].handlers.onDone({});
  assert.equal(requests.length, 3, 'nothing is restored from an unknown trash');
  assert.equal(failed.message, 'That trash folder is not available');
});

test('the window that started a transfer owns its conflicts', () => {
  const { c, requests } = service();
  const owner = { name: 'window 2' };
  c.beginTransfer('copy', ['/a'], '/dest', 'ask', owner);
  assert.equal(c.transferOwner(1), owner);
  requests[0].handlers.onError({ id: 1, code: 'ECANCELED' });
  assert.equal(c.transferOwner(1), null);
});

test('a new link undoes to the trash and redoes as the same link', () => {
  const { c, requests } = service();
  c.makeLink('/dest/shortcut', '/home/me/notes.txt', () => {}, () => {});
  requests[0].handlers.onDone({});
  assert.deepEqual(plain(requests[0].payload), { op: 'symlink', target: '/home/me/notes.txt', path: '/dest/shortcut' });
  const entry = c.undoStack[0];
  assert.equal(entry.label, 'New link');
  c.applyReverse(entry, () => {}, () => {});
  assert.deepEqual(plain(requests[1].payload), { op: 'trash', paths: ['/dest/shortcut'] });
  c.applyForward(entry, () => {}, () => {});
  assert.deepEqual(plain(requests[2].payload), { op: 'symlink', target: '/home/me/notes.txt', path: '/dest/shortcut' },
    'redo rebuilds a link, not an empty file');
});
