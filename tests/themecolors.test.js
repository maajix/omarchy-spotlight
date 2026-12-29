const assert = require("node:assert/strict")
const fs = require("node:fs")
const path = require("node:path")
const test = require("node:test")
const vm = require("node:vm")
const ArtifactChart = require("../lib/ArtifactChart.js")
const ThemeColors = require("../lib/ThemeColors.js")
const { WASH, mix, contrast, distance } = ThemeColors

const INSTALLED = "/usr/share/omarchy/themes"

// Stock palettes that each break something: low contrast, one hue, red that
// is green, no colours beyond the basics. CI has no Omarchy to read them from.
const themes = {
  "catppuccin-latte": 'background="#eff1f5"\nforeground="#4c4f69"\naccent="#1e66f5"\nred="#d20f39"\nyellow="#df8e1d"\ngreen="#40a02b"',
  "rose-pine": 'background="#faf4ed"\nforeground="#575279"\naccent="#56949f"\nred="#b4637a"\nyellow="#ea9d34"\ngreen="#286983"',
  everforest: 'background="#2d353b"\nforeground="#d3c6aa"\naccent="#7fbbb3"\nred="#e67e80"\nyellow="#dbbc7f"\ngreen="#a7c080"',
  hackerman: 'background="#0B0C16"\nforeground="#ddf7ff"\naccent="#82FB9C"\nred="#50f872"\nyellow="#50f7d4"\ngreen="#4fe88f"',
  vantablack: 'background="#000000"\nforeground="#ffffff"\naccent="#8d8d8d"\nred="#a4a4a4"\nyellow="#cecece"\ngreen="#b6b6b6"',
  white: 'background="#ffffff"\nforeground="#000000"\naccent="#6e6e6e"\nred="#2a2a2a"\nyellow="#4a4a4a"\ngreen="#3a3a3a"',
  bare: 'background = "#101315"\nforeground = "#cacccc"\naccent = "#cacccc"'
}
if (fs.existsSync(INSTALLED)) for (const name of fs.readdirSync(INSTALLED)) {
  const file = path.join(INSTALLED, name, "colors.toml")
  if (fs.existsSync(file)) themes[name] = fs.readFileSync(file, "utf8")
}

function load(toml) {
  const value = key => (toml.match(new RegExp(`^${key}\\s*=\\s*"(#[0-9A-Fa-f]{6})"`, "m")) || [])[1]
  return { ...ThemeColors.parse(toml), foreground: value("foreground"), background: value("background"),
           accent: value("accent"), urgent: value("red"), warning: value("yellow") }
}

// Every surface the QML puts text on, washes stacked in the same order.
function grounds(theme, colors) {
  const top = mix(colors.surfaceTop, theme.accent, WASH.glow)
  return {
    glass: colors.background,
    "control on glass": mix(colors.background, theme.foreground, WASH.fill),
    "hovered control": mix(colors.background, theme.foreground, WASH.fillHot),
    "selected row": mix(colors.background, theme.foreground, WASH.selected),
    "selected control": mix(colors.background, theme.accent, WASH.tint),
    card: colors.surface,
    "card top": top,
    "tile on card": mix(top, theme.foreground, WASH.fill),
    "tile at the card's foot": mix(colors.surface, theme.foreground, WASH.fill),
    "recommended column": mix(colors.surfaceTop, theme.accent, WASH.tint),
    "diff hunk": mix(colors.background, theme.accent, WASH.tint)
  }
}

// Runs the card's own paint code: which colours it strokes, over which shading.
function paintLines(colors, count) {
  const qml = fs.readFileSync(path.join(__dirname, "..", "ui/artifacts/ChartArtifact.qml"), "utf8")
  const series = Array.from({ length: count }, (_, index) => ({ label: "S" + index, values: [index + 1, 5 - index, 3] }))
  const washes = [], strokes = []
  const ctx = new Proxy({
    createLinearGradient: () => ({ stops: [], addColorStop(_, stop) { this.stops.push(stop) } }),
    fill() { if (this.fillStyle.stops) washes.push(...this.fillStyle.stops) },
    stroke() { if (colors.includes(this.strokeStyle)) strokes.push({ color: this.strokeStyle, washes: [...washes] }) }
  }, { get: (target, key) => key in target ? target[key] : () => {} })
  vm.runInNewContext("(function() {" + qml.match(/      onPaint: \{\n([\s\S]*?)\n      \}/)[1] + "})()", {
    getContext: () => ctx, width: 400, height: 236, ChartMath: ArtifactChart, Util: { alpha: (color, share) => ({ color, share }) },
    chartCard: { artifact: { variant: "line", labels: ["A", "B", "C"], series }, donut: false, selected: -1, colors,
                 scale: ArtifactChart.extent(series), chrome: { line: "line", dim: "dim" } }
  })
  return strokes
}

for (const [name, toml] of Object.entries(themes)) {
  const theme = load(toml), colors = ThemeColors.tokens(theme)

  test(`${name}: text reads on every surface`, () => {
    // A theme whose own text falls short cannot be improved on from here.
    const text = { foreground: theme.foreground, secondary: colors.secondary, dim: colors.dim,
                   accentInk: colors.accentInk, selectedText: colors.selectedText, success: colors.success,
                   warning: colors.warning, error: colors.error }
    for (const [where, ground] of Object.entries(grounds(theme, colors))) {
      for (const [role, color] of Object.entries(text))
        assert.ok(contrast(color, ground) >= Math.min(4.5, contrast(theme.foreground, ground)),
          `${role} on ${where}: ${contrast(color, ground).toFixed(2)}`)
    }
  })

  test(`${name}: tinted rows and buttons read`, () => {
    const tile = mix(mix(colors.surfaceTop, theme.accent, WASH.glow), theme.foreground, WASH.fill)
    for (const role of ["success", "warning", "error"]) {
      const row = mix(colors.background, colors[role], WASH.tint)
      assert.ok(contrast(colors[role], row) >= 4.5, `${role} on its diff row`)
      assert.ok(contrast(theme.foreground, row) >= 4.5, `text on the ${role} diff row`)
      assert.ok(contrast(colors[role], mix(tile, colors[role], WASH.tint)) >= 4.5, `${role} on its own chip`)
    }
    const armed = mix(colors.background, colors.error, WASH.armed)
    for (const role of ["error", "selectedText"])
      assert.ok(contrast(colors[role], armed) >= 4.5, `${role} on an armed row: ${contrast(colors[role], armed).toFixed(2)}`)
    assert.ok(contrast(colors.background, colors.accentInk) >= 4.5, "primary button label")
    assert.ok(contrast(colors.background, mix(colors.accentInk, theme.foreground, 0.12)) >= 4.5, "hovered button label")
    assert.ok(contrast(colors.background, colors.success) >= 4.5, "tick on a done task")
    assert.ok(contrast(colors.background, theme.accent) >= 3, "switch knob")
  })

  test(`${name}: colours that carry meaning stay apart`, () => {
    assert.ok(distance(colors.success, colors.error) >= 0.15, "added and removed")
    assert.ok(distance(colors.success, colors.warning) >= 0.15, "done and current")
  })

  test(`${name}: eight chart colours stand out from the card and each other`, () => {
    const colours = ThemeColors.series(theme)
    const { card, "card top": top, "tile on card": tile, "tile at the card's foot": foot } = grounds(theme, colors)
    assert.equal(colours.length, 8)
    colours.forEach((color, index) => {
      for (const [where, ground] of Object.entries({ card, top, tile, foot }))
        assert.ok(contrast(color, ground) >= 3, `${color} on ${where}: ${contrast(color, ground).toFixed(2)}`)
      colours.slice(0, index).forEach(other => assert.ok(distance(color, other) >= 0.1, `${color} and ${other}`))
    })
  })
}

for (const [name, toml] of Object.entries(themes)) {
  test(`${name}: lines that cross still stand out from what is under them`, () => {
    const theme = load(toml), colors = ThemeColors.tokens(theme), all = grounds(theme, colors)
    const strokes = paintLines(ThemeColors.series(theme), 4)
    assert.equal(strokes.length, 4)
    for (const { color, washes } of strokes) for (const where of ["tile on card", "tile at the card's foot"])
      for (const ground of [all[where], ...washes.map(wash => mix(all[where], wash.color, wash.share))])
        assert.ok(contrast(color, ground) >= 3, `${color} on ${where}: ${contrast(color, ground).toFixed(2)}`)
  })
}

test("only a chart with a single line is shaded", () => {
  const colors = ThemeColors.series(load(themes.everforest))
  assert.deepEqual([1, 2, 4].map(count => paintLines(colors, count)[0].washes.length), [2, 0, 0])
})

test("a missing colour falls back, and theme files parse in both spellings", () => {
  assert.deepEqual(ThemeColors.parse('green = "#a6e3a1" # leaf\nblue = \'#89b4fa\'\norange=#fab387\nnot a colour'),
    { green: "#a6e3a1", magenta: undefined, cyan: undefined, blue: "#89b4fa", orange: "#fab387" })
  assert.equal(ThemeColors.parse('color2 = "#40a02b"').green, "#40a02b")
  assert.equal(ThemeColors.parse(undefined).green, undefined)
  const colors = ThemeColors.tokens({ foreground: "#cacccc", background: "#101315", accent: "#cacccc" })
  for (const color of Object.values(colors)) assert.match(color, /^#[0-9a-f]{6}$/)
})
