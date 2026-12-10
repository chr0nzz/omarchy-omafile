'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const load = require('./load.js');
const apps = load('LinkoderApps.js');
const model = load('Model.js');
const plain = x => JSON.parse(JSON.stringify(x));
const url = "https://example.org/make/#m:An+Encoded&Fragment%25#'tail";
const entries = [{ id: 'org.example.Photo', name: 'Photo' }, { id: 'ghost', noDisplay: true },
                 { id: 'org.example.Term', name: 'Console' }];

function open(choice, command, app) {
  const calls = [];
  const error = apps.open(url, choice, command, id => id === 'org.example.Photo' ? app : null,
                          u => calls.push(u), spec => calls.push(plain(spec)), model);
  return {error, calls};
}

test('Linkoder enumerates visible desktop IDs, filters by name or ID and retains the saved choice', () => {
  const ids = (choice, query) => Array.from(apps.options(entries, choice, query), a => a.value);
  assert.deepEqual(ids('', ''), ['', 'command', 'app:org.example.Term', 'app:org.example.Photo']);
  assert.deepEqual(ids('', 'photo'), ['', 'command', 'app:org.example.Photo']);
  assert.deepEqual(ids('app:org.example.Photo', 'org.example.Term'), ids('', ''));
  assert.match(apps.options(entries, 'app:missing', 'none')[2].label, /Unavailable: missing/);
});

test('Linkoder leaves the system default alone and passes the exact URL to a custom executable', () => {
  assert.deepEqual(open('', '', null), {error: '', calls: [url]});
  assert.deepEqual(open('command', '"/opt/My Viewer/app" --new-window', null),
                   {error: '', calls: [{command: ['/opt/My Viewer/app', '--new-window', url]}]});
});

test('desktop launch honors Exec, terminal and working directory even for a non-browser', () => {
  assert.deepEqual(open('app:org.example.Photo', '', {
    command: ['viewer', '--open=%u'], workingDirectory: '/opt/tools', runInTerminal: true
  }), {error: '', calls: [{command: ['xdg-terminal-exec', 'viewer', '--open=' + url], workingDirectory: '/opt/tools'}]});
  for (const cmd of [['viewer'], ['viewer', '%U']])
    assert.deepEqual(open('app:org.example.Photo', '', {command: cmd}).calls, [{command: ['viewer', url]}]);
});

test('missing applications and empty commands never launch a substitute', () => {
  for (const result of [open('app:missing', '', null), open('command', '  ', null)]) {
    assert.deepEqual(result.calls, []);
    assert.match(result.error, /Settings > Linkoder/);
  }
});
