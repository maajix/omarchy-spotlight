// The Omarchy menu as Spotlight rows. A place in the tree is written into the
// query like a folder path, `menu:install/browser/`, so completion, history
// and a keybinding's payload all reach it the same way.
var PREFIX = "menu:"
var MAX_DEPTH = 32

function queryFor(id) { return PREFIX + String(id).replace(/\./g, "/") + "/" }

function opens(item) { return item.apps === true || item.menu === item.id }

function find(items, id) {
  for (var i = 0; i < items.length; i++) if (items[i].id === id) return items[i]
  return null
}

// The deepest submenu the text names, and what is typed after it.
function locate(items, text) {
  var typed = String(text || "")
  var lower = PREFIX + typed.toLowerCase()
  var at = null
  var length = PREFIX.length
  for (var i = 0; i < items.length; i++) {
    if (!opens(items[i])) continue
    var path = queryFor(items[i].id).toLowerCase()
    if (path.length > length && lower.indexOf(path) === 0) {
      at = items[i]
      length = path.length
    }
  }
  return { item: at, text: typed.slice(length - PREFIX.length).trim() }
}

// One level up: from a search to the submenu it ran in, from there to its
// parent. `key` is the row to land on, null means there is nothing above.
function back(items, text) {
  var at = locate(items, text)
  if (at.text) return { query: at.item ? queryFor(at.item.id) : PREFIX, key: "" }
  if (!at.item) return null
  var parent = find(items, at.item.parent)
  return { query: parent && opens(parent) ? queryFor(parent.id) : PREFIX, key: "menu:" + at.item.id }
}

function packageVerb(item) {
  var top = item.id.split(".")[0]
  return top === "install" ? "Install" : top === "remove" ? "Remove" : ""
}

// `label` becomes the row's accessory after ranking: Fuzzy searches that, and
// "act" would find every action by its label.
function row(item) {
  var verb = packageVerb(item)
  var spec = {
    key: "menu:" + item.id, title: item.title, subtitle: item.subtitle,
    icon: item.icon || "󰣇", iconFont: item.iconFont, resultType: "action",
    keywords: [item.keywords, item.description].join(" ")
  }
  if (item.disabled) {
    // Omarchy's own marker for software that is already there.
    spec.kind = "noop"
    spec.label = verb === "Install" ? "✓ Installed" : "✓"
  } else if (item.menu || item.apps) {
    spec.kind = "view"
    spec.label = "Menu"
    spec.primaryLabel = "Open menu"
    spec.payload = { query: queryFor(item.menu || item.id) }
  } else {
    spec.kind = item.argv ? "shell" : "menu-route"
    spec.label = item.checked ? "✓" : verb || "Action"
    spec.primaryLabel = verb || "Run"
    spec.payload = item.argv ? { argv: item.argv } : { id: item.route, action: item.action }
  }
  return spec
}

function isBelow(items, item, ancestor) {
  for (var depth = 0; item && depth < MAX_DEPTH; depth++) {
    if (item.parent === ancestor) return true
    item = find(items, item.parent)
  }
  return false
}

// The children of a submenu, or with text everything below it to search in.
function rows(items, at) {
  var id = at.item ? at.item.id : "root"
  var out = []
  for (var i = 0; i < items.length; i++) {
    var item = items[i]
    if (at.text ? at.item && !isBelow(items, item, id) : item.parent !== id) continue
    var spec = row(item)
    if (!at.text) spec.subtitle = item.description
    out.push(spec)
  }
  return out
}

function heading(at) {
  if (!at.item) return "Omarchy menu"
  return at.item.heading || [at.item.subtitle, at.item.title].filter(Boolean).join(" › ")
}

// Menu entries for ordinary search. `known` holds the commands Commands.js
// curates: its copy wins, with the hand-written subtitle, the keywords and,
// for a toggle, the state the switch reads. On equal matches the curated rows
// come first and the entries that change packages last.
function commands(items, known, argvId) {
  var out = []
  for (var i = 0; i < items.length; i++) {
    var item = items[i]
    if (item.unlisted || (item.argv && known[argvId(item.argv)])) continue
    var spec = row(item)
    spec.packages = !!packageVerb(item) && spec.kind !== "view"
    spec.tieRank = !spec.packages ? 1 : packageVerb(item) === "Install" ? 2 : 3
    out.push(spec)
  }
  return out
}

// The curated commands, each also found by the title of the menu entry it
// replaces: `reboot` has to mean Restart, not "Reboot to BIOS".
function curated(catalogue, items, known, argvId) {
  var titles = {}
  for (var i = 0; i < items.length; i++) {
    var key = items[i].argv && known[argvId(items[i].argv)]
    if (key) titles[key] = items[i].title
  }
  return catalogue.map(function(c) {
    var title = titles[c.key]
    return title ? Object.assign({}, c, { alias: title, keywords: c.keywords + " " + title }) : c
  })
}

if (typeof module !== "undefined") {
  module.exports = { locate: locate, back: back, rows: rows, heading: heading,
    commands: commands, curated: curated, queryFor: queryFor }
}
