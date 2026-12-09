// `fd` has no relevance order of its own: without this, results render in
// whatever order a parallel filesystem walk found them, which is not even
// stable between two runs of the same query.
//
// Deliberately not Fuzzy.js: Fuzzy matches a composed haystack and rejects
// with -1, while a file is judged on its basename alone (the directory is the
// noise that let an unrelated deep path outrank the real folder) and is never
// rejected - `fd` already decided it belongs, this only decides where.

var FILE_TIER_EXACT = 6
var FILE_TIER_PREFIX = 5
var FILE_TIER_WORD = 4
var FILE_TIER_SUBSTRING = 3
var FILE_TIER_METADATA = 2
var FILE_TIER_RESIDUAL = 1
var FILE_TIER_STEP = 10000

// Search runs on every keystroke (see fileDebounce in Spotlight.qml), so
// most of typing is a prefix of the target. With a full FILE_TIER_STEP here,
// no depth penalty could close the gap: "Download" ranked a Go module cache
// named "download" above ~/Downloads, and "doc", "app" and "key" did the same
// to ~/docs, ~/Applications and KeychainHelper.swift. Only the EXACT-to-PREFIX
// gap shrinks; the penalty cap and every lower tier boundary stay a full
// step, so a weak match still cannot climb tiers. 200 leaves about 3x margin
// under the shallowest noise measured (a 4-deep cache, 4 * 150 = 600).
var FILE_PREFIX_GAP = 200

function tierBase(tier) {
  if (tier === FILE_TIER_PREFIX) return FILE_TIER_EXACT * FILE_TIER_STEP - FILE_PREFIX_GAP
  return tier * FILE_TIER_STEP
}

// A term `fd` only admitted through its regex (not a literal hit in the name
// - a directory component, or a multi-term --and match) still gets the
// lowest tier rather than being dropped.
function nameTier(name, term) {
  var n = String(name || "").toLowerCase()
  var t = String(term || "").toLowerCase()
  if (!t) return FILE_TIER_RESIDUAL
  if (n === t) return FILE_TIER_EXACT
  if (n.indexOf(t) === 0) return FILE_TIER_PREFIX
  var idx = n.indexOf(t)
  if (idx < 0) {
    var parts = n.split(/[^a-z0-9]+/)
    var acronym = ""
    for (var i = 0; i < parts.length; i++) if (parts[i]) acronym += parts[i].charAt(0)
    return acronym.indexOf(t) >= 0 ? FILE_TIER_METADATA : FILE_TIER_RESIDUAL
  }
  var prev = n.charAt(idx - 1)
  return /[a-z0-9]/i.test(prev) ? FILE_TIER_SUBSTRING : FILE_TIER_WORD
}

// The combined tier is only as good as the term that matches the name
// worst - a term that only matched elsewhere (an --and'd extension inside a
// regex, a directory component) does not get to borrow another term's exact
// hit.
function matchTier(name, terms) {
  var tier = FILE_TIER_EXACT
  for (var i = 0; i < terms.length; i++) {
    tier = Math.min(tier, nameTier(name, terms[i]))
  }
  return tier
}

// Capped below FILE_TIER_STEP, so it cannot cross the PREFIX-to-WORD or
// weaker tier boundaries; only the smaller FILE_PREFIX_GAP lets a shallow
// near-complete target beat a deeply buried exact-name cache entry. Relative
// to `searchRoot`, so a dotdir the user navigated into
// (`~/.config/retroarch/...`) is not penalized for being hidden or deep -
// only what lies below the root they chose is.
function pathPenalty(dir, name, searchRoot) {
  // Not `root`: without .pragma library this runs in Spotlight.qml's scope,
  // where `root` is its Item id, and a later edit reaching for it here would
  // silently get this string instead.
  var base = String(searchRoot || "").replace(/\/+$/, "")
  var d = String(dir || "")
  var rel = d.indexOf(base) === 0 ? d.slice(base.length) : d
  var segments = rel.split("/").filter(function(s) { return s.length > 0 })
  var hiddenAncestor = segments.some(function(s) { return s.charAt(0) === "." })
  var hiddenName = String(name || "").charAt(0) === "."
  var penalty = segments.length * 150 + (hiddenAncestor ? 1500 : 0) + (hiddenName ? 500 : 0)
  return Math.min(penalty, FILE_TIER_STEP - 1)
}

// Ties fall back to the path, never to the arrival order of `fd`'s walk.
// `maxTerms` should match the helper's own term cap: scoring terms `fd`
// never saw drops every candidate to the residual tier and the name-match
// signal disappears. Omit it where the helper does not cap terms.
function rank(list, pattern, searchRoot, maxTerms) {
  var terms = String(pattern || "").split(/\s+/).filter(function(s) { return s.length > 0 })
  if (maxTerms > 0) terms = terms.slice(0, maxTerms)
  var browsing = terms.length === 0 || (terms.length === 1 && terms[0] === ".")
  var scored = list.map(function(f) {
    var tier = browsing ? FILE_TIER_EXACT : matchTier(f.name, terms)
    var penalty = pathPenalty(f.dir, f.name, searchRoot)
    return { f: f, score: tierBase(tier) - penalty }
  })
  scored.sort(function(a, b) {
    if (b.score !== a.score) return b.score - a.score
    var an = (a.f.path || "").toLowerCase()
    var bn = (b.f.path || "").toLowerCase()
    if (an !== bn) return an < bn ? -1 : 1
    var ao = a.f.path || ""
    var bo = b.f.path || ""
    if (ao < bo) return -1
    if (ao > bo) return 1
    return 0
  })
  return scored.map(function(s) { return s.f })
}

if (typeof module !== "undefined") {
  module.exports = {
    nameTier: nameTier,
    matchTier: matchTier,
    pathPenalty: pathPenalty,
    rank: rank,
    FILE_TIER_EXACT: FILE_TIER_EXACT,
    FILE_TIER_PREFIX: FILE_TIER_PREFIX,
    FILE_TIER_WORD: FILE_TIER_WORD,
    FILE_TIER_SUBSTRING: FILE_TIER_SUBSTRING,
    FILE_TIER_METADATA: FILE_TIER_METADATA,
    FILE_TIER_RESIDUAL: FILE_TIER_RESIDUAL,
    FILE_TIER_STEP: FILE_TIER_STEP,
    FILE_PREFIX_GAP: FILE_PREFIX_GAP
  }
}
