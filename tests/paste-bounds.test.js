// Qt's own paste reads the whole clipboard on the shell thread before any
// length limit applies. Every editable field must paste through BoundedPaste,
// and a Controls field must not offer its built-in context menu, whose Paste
// is Qt's own.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const root = path.resolve(__dirname, '..');
function qmlFiles(dir) {
  return fs.readdirSync(dir, {withFileTypes: true}).flatMap(entry => {
    if (entry.name.startsWith('.') || entry.name === 'node_modules' || entry.name === 'tests') return [];
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) return qmlFiles(full);
    return entry.name.endsWith('.qml') ? [full] : [];
  });
}
function blockAt(source, open) {
  let depth = 0;
  for (let i = open; i < source.length; i++) {
    if (source[i] === '{') depth++;
    else if (source[i] === '}' && --depth === 0) return source.slice(open, i + 1);
  }
  throw new Error('Unbalanced braces');
}

let editable = 0;
for (const file of qmlFiles(root)) {
  const source = fs.readFileSync(file, 'utf8');
  for (const match of source.matchAll(/\b(TextField|TextInput|TextEdit|TextArea)\s*\{/g)) {
    const body = blockAt(source, match.index + match[0].length - 1);
    if (/^\s*readOnly:\s*true\b/m.test(body)) continue;
    const where = path.relative(root, file) + ' ' + match[1];
    editable++;
    assert.match(body, /\bBoundedPaste\s*\{/, where + ' pastes without BoundedPaste');
    assert.match(body, /\.handleKey\(event\)/, where + ' does not route keys through BoundedPaste');
    if (match[1] === 'TextField' || match[1] === 'TextArea')
      assert.match(body, /ContextMenu\.menu:\s*null/, where + ' still offers the built-in Paste menu');
  }
}
assert.equal(editable, 4, 'Search, menu filter, currency and weather location are the editable fields');
console.log('Every editable field pastes through the bounded helper');
