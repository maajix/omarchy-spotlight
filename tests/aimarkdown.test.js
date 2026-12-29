const assert = require("node:assert/strict")
const test = require("node:test")
const AiMarkdown = require("../lib/AiMarkdown.js")

test("AI markdown keeps lists and tables together but spaces paragraphs and headings", () => {
  const parts = AiMarkdown.split("Intro\n\n## Beispiele\n- eins\n- zwei\n\n## Optionen\n| A | B |\n|---|---|\n| x | y |\n\n```bash\nscp a b\n```\n\nEnde")
  assert.deepEqual(parts, [
    { type: "markdown", text: "Intro" },
    { type: "markdown", text: "## Beispiele" },
    { type: "markdown", text: "- eins\n- zwei" },
    { type: "markdown", text: "## Optionen" },
    { type: "markdown", text: "| A | B |\n|---|---|\n| x | y |" },
    { type: "code", language: "bash", text: "scp a b" },
    { type: "markdown", text: "Ende" }
  ])
})

test("inline commands keep surrounding typography and escape their content", () => {
  assert.equal(AiMarkdown.highlightInlineCode("Use `scp <a&b>` now", "#a6d2ff"),
    'Use <span style="color:#a6d2ff">scp &lt;a&amp;b&gt;</span> now')
  assert.equal(AiMarkdown.highlightInlineCode("## Was ist `scp`?", "#a6d2ff"), "## Was ist scp?")
})

test("markdown links get a readable color without changing their target", () => {
  assert.equal(AiMarkdown.highlightInlineCode("Quelle: [WetterOnline](https://example.org/a?x=1&y=2)", "#a6d2ff"),
    'Quelle: <a href="https://example.org/a?x=1&amp;y=2" style="color:#a6d2ff; text-decoration:underline">WetterOnline</a>')
})

test("links preserve exclamation marks and still escape HTML attributes", () => {
  for (const prefix of ["Quelle: ", "## "]) {
    const output = AiMarkdown.highlightInlineCode(prefix + '[Maps](https://maps.google.com/data=!3m1!4b1?x=1&y="two")![x](https://example.org/image)', "#a6d2ff")
    assert.ok(output.includes('href="https://maps.google.com/data=!3m1!4b1?x=1&amp;y=&quot;two&quot;"'))
    assert.ok(output.includes('&#33;<a href="https://example.org/image"'))
    assert.doesNotMatch(output, /!\[|<img/i)
  }
})

test("provider images and HTML cannot trigger automatic requests", () => {
  for (const input of [
    '![x](https://example.org/a "title")', '![x](<https://example.org/a>)',
    '![x](HTTPS://example.org/a)', '![x][ref]\n\n[ref]: https://example.org/a',
    '![x][]', '![x]', String.raw`\![x](https://example.org/a)`,
    '`![x](https://example.org/a)`', '<img src="https://example.org/a">',
    '<IMG SRC="file:///etc/passwd">', '## `![x](https://example.org/a)`'
  ]) {
    const output = AiMarkdown.highlightInlineCode(input, "#a6d2ff")
    assert.doesNotMatch(output, /!\[|<img/i, input)
  }
})

// The regex splitter this module shipped with, kept as the reference behaviour.
function regexSplit(value) {
  var parts = [], cursor = 0, match
  value = String(value || "").replace(/\r\n/g, "\n")
  function prose(source) {
    source = source.trim()
    if (!source) return
    source = source.replace(/([^\n])\n(?=#{1,6}[ \t])/g, "$1\n\n")
      .replace(/(^#{1,6}[^\n]*)\n(?=\S)/gm, "$1\n\n")
    source.split(/\n[ \t]*\n+/).forEach(function(block) {
      if (block.trim()) parts.push({ type: "markdown", text: block.trim() })
    })
  }
  var fence = /^```([^\n]*)\n([\s\S]*?)\n```[ \t]*(?=\n|$)/gm
  while ((match = fence.exec(value)) !== null) {
    prose(value.slice(cursor, match.index))
    parts.push({ type: "code", language: match[1].trim() || "code", text: match[2] })
    cursor = fence.lastIndex
  }
  prose(value.slice(cursor))
  return parts
}

test("the fence parser matches the original regex splitter", () => {
  const pieces = ["```", "```js", "``` ", "````", "text", "", "## Head", "- item", "  ```", "a ``` b", "\t", "```py extra"]
  let seed = 7
  const next = () => (seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648
  for (let round = 0; round < 3000; round++) {
    const lines = Array.from({ length: Math.floor(next() * 12) }, () => pieces[Math.floor(next() * pieces.length)])
    const input = lines.join(next() < 0.2 ? "\r\n" : "\n")
    assert.deepEqual(AiMarkdown.split(input), regexSplit(input).slice(0, AiMarkdown.MAX_SECTIONS), JSON.stringify(input))
  }
})

test("hostile answers split and highlight in linear time", () => {
  for (const input of ["```x\n".repeat(4096), "[".repeat(16384), "[a](https://" + "a".repeat(16384), "a\n\n".repeat(5461)]) {
    const started = Date.now()
    AiMarkdown.split(input).forEach(part => AiMarkdown.highlightInlineCode(part.text))
    AiMarkdown.highlightInlineCode(input, "#a6d2ff")
    assert.ok(Date.now() - started < 250, JSON.stringify(input.slice(0, 12)) + " took " + (Date.now() - started) + " ms")
  }
})

test("long answers keep a bounded number of sections and lose no text", () => {
  const parts = AiMarkdown.split(Array.from({ length: 500 }, (_, i) => "p" + i).join("\n\n") + "\n\n```sh\nls\n```")
  assert.equal(parts.length, AiMarkdown.MAX_SECTIONS)
  const tail = parts[parts.length - 1]
  assert.equal(tail.type, "markdown")
  assert.ok(tail.text.startsWith("p" + (AiMarkdown.MAX_SECTIONS - 1) + "\n\n"))
  assert.ok(tail.text.endsWith("p499\n\n```sh\nls\n```"))
})
