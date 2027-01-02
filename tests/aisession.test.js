const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require.resolve('../Spotlight.qml'), 'utf8');
const notifications = [];
const noop = () => {};
const root = {
  opened: true, aiActive: false, aiBusy: false, aiGeneration: 0, aiQuery: '',
  aiResult: null, aiError: '', aiProgress: '', aiReadPosition: 0, aiProcess: null,
  query: '', maxPayloadChars: 2048, maxQueryChars: 512, maxHelperPayloadChars: 262144,
  pluginId: 'io.github.maajix.spotlight', appLibrary: null,
  settings: {aiEnabled: true, aiProvider: 'codex', aiModel: '', aiEffort: '', aiWebSearch: false},
  clipboardRows: [], fileRows: [], suggestionRows: [],
  currencySession: require('../lib/Currency.js').createSession(),
  setupPending: () => false, clipboardSearchTarget: () => null, fileSearchTarget: () => null,
  helperArgv: args => ['python3', 'spotlight-helper', ...args]
};
for (const name of ['resetFolders', 'leaveSettingsPanel', 'stopCurrencyProcess', 'resetView', 'updateCurrency', 'syncView', 'refreshPluginCommands',
    'rebuild', 'refreshSettings', 'refreshReminders', 'refreshToggleStates', 'refreshMenuCommands', 'resumeTour']) root[name] = noop;
const context = vm.createContext({root, Query: require('../lib/Query.js'), Currency: require('../lib/Currency.js'),
  WeatherIntent: require('../lib/WeatherIntent.js'), Web: require('../lib/Web.js'),
  AiOptions: require('../lib/AiOptions.js'),
  Qt: {callLater: fn => fn()}, Util: {execArgv: argv => notifications.push(Array.from(argv))},
  tour: {started: false}, panel: {clearBlurBeforeHiding: noop},
  pointerGate: {reset: noop}, resultList: {positionViewAtBeginning: noop},
  aiPanel: {restoringScroll: false, restoreScroll(position) { this.restored = position; }},
  aiProcessComponent: {createObject(parent, properties) {
    return {...properties, running: false, write(value) { this.input = value; }, destroy: noop};
  }}
});
for (const name of ['currencyDebounce', 'suggestDebounce', 'fileDebounce', 'clipboardDebounce', 'tldrDebounce',
    'previewDebounce', 'typingGuard'])
  context[name] = {stop: noop, restart: noop};
for (const name of ['suggestProc', 'fileProc', 'clipboardProc', 'tldrProc']) context[name] = {running: false};
for (const name of ['open', 'close', 'finishClose', 'stopQueryWork', 'stopAi', 'startAi', 'handleAiLine', 'notifyAiFinished',
    'failAi', 'helperReply', 'helperError', 'loadSettings', 'finishSettingsRead', 'clearFileReveal', 'cancelPreviewRequest']) {
  const match = source.match(new RegExp('^  function ' + name + '\\((.*?)\\) \\{\\n([\\s\\S]*?)^  \\}', 'm'));
  assert.ok(match, 'Missing QML lifecycle function ' + name);
  root[name] = vm.runInContext('(function(' + match[1] + ') {' + match[2] + '})', context);
}
const queryChanged = source.match(/^  onQueryChanged: \{\n([\s\S]*?)^  \}/m);
context.queryChanged = vm.runInContext('(function() {' + queryChanged[1] + '})', context);
context.input = {forceActiveFocus: noop};
Object.defineProperty(context.input, 'text', {
  get: () => root.query,
  set(value) { if (value !== root.query) { root.query = value; context.queryChanged(); } }
});
const event = (type, value, generation = root.aiGeneration) =>
  root.handleAiLine(JSON.stringify({ok: true, event: type, ...value}), generation);

root.opened = false;
root.aiModels = {claude: [], codex: [], opencode: [{id: "opencode/model"}]};
root.finishSettingsRead(JSON.stringify({ok: true, aiModels: {claude: [{id: "sonnet"}], codex: [], opencode: []},
  settings: {reduceMotion: true, aiEnabled: true, aiProvider: "opencode", aiModel: "opencode/model"}}));
assert.equal(root.aiModels.opencode[0].id, "opencode/model", 'Local settings reads preserve the fetched OpenCode catalog');
assert.equal(root.aiModels.claude[0].id, "sonnet", 'Local settings reads still refresh the Claude catalog');
assert.equal(root.settings.reduceMotion, true, 'The motion preference survives loading settings');
assert.equal(root.settings.aiProvider, "opencode", 'The OpenCode provider survives loading settings');
assert.equal(root.settings.aiModel, "opencode/model", 'The OpenCode model survives loading settings');
root.settingsReadStale = true;
root.finishSettingsRead(JSON.stringify({ok: true, aiModels: {claude: [{id: "opus"}], codex: [{id: "gpt"}], opencode: []},
  settings: {reduceMotion: false}}));
assert.deepEqual([root.aiModels.claude[0].id, root.aiModels.codex[0].id, root.aiModels.opencode[0].id], ["opus", "gpt", "opencode/model"],
  'A read overtaken by a write still refreshes the Claude and Codex lists');
assert.equal(root.settings.reduceMotion, true, 'Its settings are not applied');
root.settingsReadStale = false;
root.opened = true;

context.input.text = 'ai: explain DNS resolution';
root.startAi();
const first = root.aiProcess, generation = root.aiGeneration;
assert.deepEqual(JSON.parse(first.input), {query: 'explain DNS resolution', weatherLocation: ''});
root.close();
assert.equal(first.running, true, 'Hiding Spotlight must not stop its AI process');
event('progress', {text: 'Checking the lookup stages…'});
root.open('{}');
assert.equal(root.aiProcess, first, 'Reopening must reuse the running request');
assert.equal(root.aiGeneration, generation);
assert.equal(root.aiBusy, true);
assert.equal(root.aiActive, true);
assert.match(root.aiProgress, /lookup stages/);

context.input.text = 'terminal'; // Ordinary Spotlight searches can run alongside AI.
assert.equal(root.aiActive, false);
assert.equal(first.running, true, 'Typing another search must not cancel submitted AI work');
root.close();
event('result', {result: {text: 'DNS answer', commands: [], artifacts: []}});
assert.equal(root.aiResult.text, 'DNS answer');
assert.equal(root.aiBusy, false);
assert.equal(notifications.length, 1);
assert.equal(notifications[0][0], 'omarchy');
assert.ok(notifications[0].includes('Spotlight answer is ready'));
assert.deepEqual(notifications[0].slice(-6), ['--exec', 'omarchy-shell', 'shell', 'summon', root.pluginId, '{}']);
event('result', {result: {text: 'Duplicate answer'}});
assert.equal(notifications.length, 1, 'Only one completion toast per request');
root.open('{}');
assert.equal(context.input.text, 'ai: explain DNS resolution');
assert.equal(root.aiActive, true);
assert.equal(root.aiResult.text, 'DNS answer');
root.aiReadPosition = 137;
root.close(); root.open('{}');
assert.equal(context.aiPanel.restored, 137, 'Completed answers retain the reading position');

context.input.text = 'ai: make a checklist';
root.startAi();
event('result', {result: {text: 'Old request'}}, generation);
assert.equal(root.aiBusy, true, 'Old completions must not replace a newer request');
event('result', {result: {text: 'Visible answer'}});
assert.equal(notifications.length, 1, 'Reading the answer should not produce a toast');

context.input.text = 'ai: test a failed request';
root.startAi();
const failed = root.aiProcess;
root.close();
context.aiRun = failed;
const exited = source.match(/id: aiProcessComponent[\s\S]*?onExited: Qt\.callLater\(function\(\) \{([\s\S]*?)^      \}\)/m);
vm.runInContext('(function() {' + exited[1] + '})()', context);
assert.equal(root.aiBusy, false, 'A background process exit must leave the busy state');
assert.match(root.aiError, /stopped before/);
assert.equal(notifications.length, 2);
root.open('{}');
assert.match(root.aiError, /stopped before/);
root.startAi();
const cancelled = root.aiProcess, cancelledGeneration = root.aiGeneration;
root.stopAi();
assert.equal(cancelled.running, false, 'Explicit Cancel stops the request');
event('result', {result: {text: 'Cancelled response'}}, cancelledGeneration);
assert.equal(root.aiResult, null);
assert.equal(root.aiQuery, '');
assert.equal(notifications.length, 2);
console.log('AI requests survive hiding, reopening and other searches; completion, errors and cancellation are retained correctly');

root.settings.aiEnabled = true;
context.input.text = 'ai: background disable test';
root.startAi();
const disabledProcess = root.aiProcess, disabledGeneration = root.aiGeneration;
root.close();
root.loadSettings(JSON.stringify({ok: true, settings: {aiEnabled: false, aiProvider: 'codex'}}));
assert.equal(disabledProcess.running, false, 'Disabling AI cancels even while hidden');
assert.equal(root.aiBusy, false);
event('result', {result: {text: 'Disabled response'}}, disabledGeneration);
assert.equal(root.aiResult, null);

root.settings.aiEnabled = true;
for (const state of ['busy', 'result', 'error']) {
  context.input.text = 'ai: clear ' + state;
  root.startAi();
  const clearedProcess = root.aiProcess, clearedGeneration = root.aiGeneration;
  if (state === 'result') event('result', {result: {text: 'Answer to discard'}});
  if (state === 'error') root.failAi('Error to discard');
  const notificationCount = notifications.length;
  context.input.text = '';
  assert.equal(clearedProcess.running, false, 'Clearing the query stops its AI process');
  event('result', {result: {text: 'Late answer'}}, clearedGeneration);
  assert.equal(notifications.length, notificationCount, 'Cleared requests cannot notify later');
  for (let reopen = 0; reopen < 2; reopen++) {
    root.close(); root.open('{}');
    assert.equal(context.input.text, '', 'A cleared ' + state + ' query must stay cleared');
    assert.equal(root.aiActive, false);
    assert.equal(root.aiBusy, false);
    assert.equal(root.aiResult, null);
    assert.equal(root.aiError, '');
    assert.equal(root.aiQuery, '');
  }
}

root.settings.aiWebSearch = true;
root.settings.artifactSettings = {weather: {defaultLocation: 'Berlin'}};
for (const [query, location, weather] of [
  ['rain gauge arduino code', '', 'false'],
  ['Will it rain tomorrow?', 'Berlin', 'true']
]) {
  context.input.text = 'ai: ' + query;
  root.startAi();
  assert.equal(Array.from(root.aiProcess.command).slice(-1)[0], weather, 'Only weather requests select the weather schema');
  assert.equal(JSON.parse(root.aiProcess.input).weatherLocation, location, 'Only weather requests send the saved location');
  assert.ok(!Array.from(root.aiProcess.command).includes('Berlin'), 'The saved location never travels in argv');
  root.stopAi();
}
