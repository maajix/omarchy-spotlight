// Alphas of the washes text can sit on; the contrast test stacks the same ones.
var WASH = { surface: 0.04, fill: 0.04, fillHot: 0.08, selected: 0.12, armed: 0.2, tint: 0.1, gradient: 0.05, glow: 0.03 }

// Mid-tones: each keeps 3:1 on near-black and on white, for themes that lack a
// colour or give two meanings the same one.
var FALLBACK = { success: "#2f9e6e", warning: "#b7802a", error: "#d0564f" }
var SERIES = ["#4a90d9", "#b7802a", "#2f9e6e", "#c9609a", "#8f7be0", "#7f8f2e", "#d0564f", "#6f8095"]

function rgb(color) {
  if (typeof color !== "string") return color
  return { r: parseInt(color.slice(1, 3), 16) / 255, g: parseInt(color.slice(3, 5), 16) / 255,
           b: parseInt(color.slice(5, 7), 16) / 255 }
}

// Opaque hex in and out: Rich Text and Canvas take it as readily as QML does.
function mix(from, to, share) {
  from = rgb(from)
  to = rgb(to)
  return "#" + ["r", "g", "b"].map(function(key) {
    return ("0" + Math.round((from[key] + (to[key] - from[key]) * share) * 255).toString(16)).slice(-2)
  }).join("")
}

function luminance(color) {
  color = rgb(color)
  function channel(value) { return value <= 0.03928 ? value / 12.92 : Math.pow((value + 0.055) / 1.055, 2.4) }
  return 0.2126 * channel(color.r) + 0.7152 * channel(color.g) + 0.0722 * channel(color.b)
}

function contrast(a, b) {
  a = luminance(a)
  b = luminance(b)
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05)
}

function distance(a, b) {
  a = rgb(a)
  b = rgb(b)
  return Math.sqrt(Math.pow(a.r - b.r, 2) + Math.pow(a.g - b.g, 2) + Math.pow(a.b - b.b, 2))
}

// Moves a colour toward `limit` until it reads on every ground, and on `tinted`
// when that ground is washed with the colour itself.
function legible(color, limit, grounds, minimum, tinted) {
  for (var step = 0; step < 20; step++) {
    var candidate = mix(color, limit, step / 20)
    var all = tinted ? grounds.concat(mix(tinted, candidate, WASH.tint)) : grounds
    if (all.every(function(ground) { return contrast(candidate, ground) >= minimum })) return candidate
  }
  return mix(limit, limit, 0)
}

// Black or white, whichever stands out more: heading there keeps a hue that
// mixing with the theme's text colour would grey out.
function pole(ground) { return contrast("#000000", ground) > contrast("#ffffff", ground) ? "#000000" : "#ffffff" }

function parse(toml) {
  var named = {}
  String(toml || "").split("\n").forEach(function(line) {
    var match = line.match(/^\s*([A-Za-z0-9_-]+)\s*=\s*["']?(#[0-9A-Fa-f]{6})\b/)
    if (match) named[match[1]] = match[2]
  })
  return { green: named.green || named.color2, magenta: named.magenta || named.color5,
           cyan: named.cyan || named.color6, blue: named.blue || named.color4, orange: named.orange }
}

function tokens(theme) {
  var background = mix(theme.background, theme.background, 0)
  var surface = mix(background, theme.foreground, WASH.surface)
  var surfaceTop = mix(surface, theme.accent, WASH.gradient)
  var tile = mix(mix(surfaceTop, theme.accent, WASH.glow), theme.foreground, WASH.fill)
  var grounds = [mix(background, theme.foreground, WASH.selected), tile, mix(surfaceTop, theme.accent, WASH.tint)]
  var away = pole(background)
  function ink(color) { return legible(color, away, grounds, 4.5, tile) }
  // Faint text stops at the theme's own text colour, so it never outshines it.
  function faint(share) { return legible(mix(background, theme.foreground, share), theme.foreground, grounds, 4.5) }
  // A theme may paint red and green alike; the meaning has to survive that.
  function apart(color, fallback, other) {
    var own = ink(color || fallback)
    return distance(own, other) < 0.15 ? ink(fallback) : own
  }
  var success = ink(theme.green || FALLBACK.success)
  return {
    background: background, surface: surface, surfaceTop: surfaceTop, tile: tile,
    secondary: faint(0.8), dim: faint(0.6), accentInk: ink(theme.accent),
    selectedText: ink(theme.selectedText || theme.accent), success: success,
    warning: apart(theme.warning, FALLBACK.warning, success), error: apart(theme.urgent, FALLBACK.error, success)
  }
}

// Eight chart colours: the theme's own while they differ, then the fallbacks.
function series(theme) {
  // The plot is a tile on the card's gradient, its legend sits on the card itself.
  var card = tokens(theme), grounds = [card.surface, card.tile], chosen = [], spare = []
  ;[theme.accent, theme.magenta, theme.green, theme.orange, theme.cyan, theme.blue].concat(SERIES).forEach(function(color) {
    if (!color) return
    color = legible(color, pole(card.surface), grounds, 3)
    var near = chosen.some(function(other) { return distance(other, color) < 0.2 })
    ;(near ? spare : chosen).push(color)
  })
  // Too few of them differ: fill up with whatever is furthest from the rest.
  function gap(color) { return Math.min.apply(null, chosen.map(function(other) { return distance(other, color) })) }
  while (chosen.length < 8) {
    spare.sort(function(a, b) { return gap(b) - gap(a) })
    chosen.push(spare.shift())
  }
  return chosen.slice(0, 8)
}

if (typeof module !== "undefined")
  module.exports = { WASH: WASH, FALLBACK: FALLBACK, mix: mix, contrast: contrast, distance: distance,
                     legible: legible, parse: parse, tokens: tokens, series: series }
