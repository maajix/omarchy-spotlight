.pragma library
.import "../../lib/ThemeColors.js" as ThemeColors

// Every control carries a palette of its own; without one shared copy of the
// result, a theme switch derives the same tokens over a hundred times.
var cache = {}
var cached = 0

function tokens(theme) {
  var key = [theme.foreground, theme.background, theme.accent, theme.selectedText,
             theme.warning, theme.urgent, theme.green].join()
  if (cache[key]) return cache[key]
  if (++cached > 16) {
    cache = {}
    cached = 1
  }
  return cache[key] = ThemeColors.tokens(theme)
}
