// Each section becomes delegates in the AI panel; past this the rest of the
// answer is one markdown block, so a hostile answer cannot stall the shell.
var MAX_SECTIONS = 200

function split(value) {
  var parts = []
  var lines = String(value || "").replace(/\r\n/g, "\n").split("\n")

  function prose(source) {
    source = source.trim()
    if (!source) return
    source = source.replace(/([^\n])\n(?=#{1,6}[ \t])/g, "$1\n\n")
      .replace(/(^#{1,6}[^\n]*)\n(?=\S)/gm, "$1\n\n")
    source.split(/\n[ \t]*\n+/).forEach(function(block) {
      if (block.trim()) parts.push({ type: "markdown", text: block.trim() })
    })
  }

  // A fence opens on any line starting with ``` and closes on the first bare
  // ``` line at least two lines later. Walking lines once keeps this linear;
  // a lazy regex rescans the rest of the answer for every unclosed fence.
  var closers = []
  lines.forEach(function(line, index) { if (/^```[ \t]*$/.test(line)) closers.push(index) })
  var start = 0, next = 0
  for (var i = 0; i < lines.length; i++) {
    if (lines[i].slice(0, 3) !== "```") continue
    while (next < closers.length && closers[next] < i + 2) next++
    if (next === closers.length) break
    var close = closers[next]
    prose(lines.slice(start, i).join("\n"))
    parts.push({ type: "code", language: lines[i].slice(3).trim() || "code", text: lines.slice(i + 1, close).join("\n") })
    start = close + 1
    i = close
  }
  prose(lines.slice(start).join("\n"))
  if (parts.length <= MAX_SECTIONS) return parts
  var tail = parts.slice(MAX_SECTIONS - 1).map(function(part) {
    if (part.type !== "code") return part.text
    return "```" + (part.language === "code" ? "" : part.language) + "\n" + part.text + "\n```"
  })
  return parts.slice(0, MAX_SECTIONS - 1).concat([{ type: "markdown", text: tail.join("\n\n") }])
}

function highlightInlineCode(value) {
  function brightLinks(source) {
    // Bounded repeats: an unbounded label backtracks quadratically over "[[[[".
    return source.replace(/\[([^\]\n]{1,300})\]\((https?:\/\/[^\s)]{1,2048})\)/g, function(_, label, url) {
      var safeLabel = label.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      url = url.replace(/&#33;/g, "!")
      var safeUrl = url.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;")
      return '<a href="' + safeUrl + '" style="color:#a6d2ff; text-decoration:underline">'
        + safeLabel + '</a>'
    })
  }
  var heading = /^#{1,6}[ \t]/.test(value) || /\n(?:=+|-+)[ \t]*$/.test(value)
  // Escape provider HTML and every image opener, including reference images.
  // Entities render as text; they cannot become Markdown image delimiters.
  return String(value).split(/(`[^`\n]+`)/g).map(function(part, index) {
    if (index % 2) {
      var code = part.slice(1, -1)
      if (heading) return code.replace(/[\\`*_\[\]<>!]/g, "\\$&")
      return '<span style="color:#a6d2ff">' + code.replace(/&/g, "&amp;")
        .replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/!/g, "&#33;") + '</span>'
    }
    return brightLinks(part.replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/!/g, "&#33;"))
  }).join("")
}

if (typeof module !== "undefined")
  module.exports = { split: split, highlightInlineCode: highlightInlineCode, MAX_SECTIONS: MAX_SECTIONS }
