'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const loadModule = require('./load.js');

const source = fs.readFileSync(path.join(__dirname, '..', 'components', 'ArchivePanel.qml'), 'utf8');

const helpers = ['clipped', 'joined', 'settled'];

function panel(names) {
  const requests = [];
  const c = vm.createContext({ Model: loadModule('Model.js') });
  for (const name of helpers.concat(names)) {
    const match = source.match(new RegExp('^  function ' + name + '\\([^]*?^  }', 'm'));
    assert.ok(match || helpers.includes(name), 'ArchivePanel has ' + name);
    if (match) vm.runInContext(match[0], c);
  }
  Object.assign(c, {
    job: 0, reading: false, storing: false, generation: 0, percent: -1, message: '', logText: '',
    path: '/home/me/photos.zip', folder: '', layer: null, layers: [], collision: null, mode: 'view', sources: [],
    kind: '', filtered: [], page: 0, pages: 1, total: 0, chosen: {}, anchorIndex: -1, mutableArchive: false,
    pendingAction: '', identity: null, choosingLayer: false, compressedTar: false, tarMode: '',
    password: { visible: false, text: '', clear() {} }, applyAll: { checked: false }, search: { text: '' },
    destination: { text: '/home/me/out' }, extractThreads: { value: 0 }, list: { positionViewAtBeginning() {} },
    browser: { statusText: '', refreshed: 0, activePane() { return { refresh: () => { c.browser.refreshed++; } }; } },
    service: {
      request: (payload, handlers) => { requests.push({ payload, handlers }); return 10 + requests.length; },
      cancel: (id) => requests.push({ cancelled: id }),
    },
  });
  return { c, requests };
}

const flood = Array.from({ length: 20000 }, (_, i) => i + ' ' + 'w'.repeat(4000));

test('a flood of 7-Zip warnings is cut before it reaches a label', () => {
  const { c, requests } = panel(['request']);
  c.request('extract', {}, null);
  requests[0].handlers.onDone({ warnings: flood, errors: [{ message: 'e'.repeat(100000) }] });
  assert.ok(c.logText.length <= 8001, 'log ' + c.logText.length);
  assert.ok(c.logText.startsWith('0 www'));
  assert.ok(c.message.length <= 1001, 'message ' + c.message.length);
});

test('a long error, prompt or file name is cut before it reaches a label', () => {
  const { c, requests } = panel(['request']);
  c.request('add', {}, null);
  requests[0].handlers.onData({ t: 'archiveWarning', seq: 1, message: 'p'.repeat(100000) });
  assert.ok(c.collision.message.length <= 2001);
  requests[0].handlers.onData({ t: 'progress', percent: 5, current: '/x/' + 'n'.repeat(100000) });
  assert.ok(c.message.length <= 301);
  requests[0].handlers.onError({ code: 'E7ZIP', message: 'f'.repeat(100000) });
  assert.ok(c.message.length <= 1001);
});

test('warnings from a listing are cut before they reach the status line', () => {
  const { c, requests } = panel(['request', 'reload']);
  c.reload();
  requests[0].handlers.onDone({ kind: 'tar', rows: [], page: 0, pages: 1, total: 0, folder: '', warnings: flood });
  assert.ok(c.message.length <= 1001, 'message ' + c.message.length);
});

test('a change that settles after the panel closed reports in the status bar', () => {
  const { c, requests } = panel(['request']);
  c.request('move', { members: ['go.txt'] }, null);
  assert.equal(requests[0].handlers.keepOnCancel, true);
  c.job = 0; c.generation++;
  requests[0].handlers.onDone({ sourceRetained: true, warnings: ['Archive left unchanged: Cancelled'] });
  assert.equal(c.browser.statusText, 'Copied out; photos.zip left unchanged');
  assert.equal(c.browser.refreshed, 1);
  c.request('add', {}, null);
  c.job = 0; c.generation++;
  requests[1].handlers.onDone({ skipped: 0 });
  assert.equal(c.browser.statusText, 'Added to photos.zip');
  c.request('move', {}, null);
  c.job = 0; c.generation++;
  requests[2].handlers.onDone({ copied: 1 });
  assert.equal(c.browser.statusText, 'Moved out of photos.zip');
  c.request('create', {}, null);
  c.job = 0; c.generation++;
  requests[3].handlers.onError({ code: 'ECANCELED', message: 'Cancelled' });
  assert.equal(c.browser.statusText, 'Archive not created');
  c.request('add', {}, null);
  c.job = 0; c.generation++;
  requests[4].handlers.onError({ code: 'ECANCELED', message: 'Cancelled' });
  assert.equal(c.browser.statusText, 'photos.zip left unchanged');
});

test('reading an archive is forgotten once cancelled', () => {
  const { c, requests } = panel(['request']);
  c.request('list', {}, null);
  assert.ok(!requests[0].handlers.keepOnCancel);
  c.job = 0; c.generation++;
  requests[0].handlers.onDone({ rows: [] });
  assert.equal(c.browser.statusText, '');
});

test('a new zip password is AES-256 unless unticked', () => {
  const { c } = panel(['start']);
  const box = (checked) => ({ checked, value: 0, currentIndex: 0, clear() {}, find: () => 0 });
  Object.assign(c, {
    format: box(), compression: box(), level: box(), method: box(), threads: box(), extractThreads: box(),
    dictionary: box(), solid: box(), repeatPassword: box(), hideNames: box(true), aes: box(false),
    output: { text: '' }, search: { text: '' }, destination: { text: '' },
    dropLayers() {}, open() {}, reload() {},
  });
  c.start('create', [{ path: '/home/me/secret.txt', name: 'secret.txt', isDir: false, isLink: false }]);
  assert.equal(c.aes.checked, true);
  assert.equal(c.hideNames.checked, false);
});

test('Move out sends the identity the listing returned and a stale archive is listed again', () => {
  const { c, requests } = panel(['request', 'reload', 'transfer']);
  c.reload();
  const identity = { dev: '1', ino: '2', size: '3', mtimeNs: '4' };
  requests[0].handlers.onDone({ kind: 'zip', rows: [], page: 0, pages: 1, total: 0, folder: '', identity });
  assert.deepEqual(c.identity, identity);
  c.chosen = { '/go.txt': true };
  c.pendingAction = 'move';
  c.transfer(true);
  assert.equal(requests[1].payload.action, 'move');
  assert.deepEqual(requests[1].payload.identity, identity);
  requests[1].handlers.onError({ code: 'ESTALE', message: 'The archive changed since it was listed; nothing was changed' });
  assert.equal(requests[2].payload.action, 'list');
  assert.equal(c.pendingAction, '');
  requests[2].handlers.onDone({ kind: 'zip', rows: [], page: 0, pages: 1, total: 0, folder: '', identity: { dev: '1', ino: '9', size: '3', mtimeNs: '4' } });
  assert.equal(c.identity.ino, '9');
  assert.equal(c.message, 'The archive changed since it was listed; nothing was changed');
});

test('a result that arrives after the panel is gone is ignored', () => {
  const { c, requests } = panel(['request']);
  c.request('add', {}, null);
  c.job = 0; c.generation++;
  c.browser = null;
  requests[0].handlers.onDone({ skipped: 0 });
});
