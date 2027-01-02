// The options whose label or value holds every typed word, in their own order.
function filter(options, text) {
  var words = String(text || "").toLowerCase().split(/\s+/).filter(Boolean)
  return options.filter(function(option) {
    var name = (option.label + " " + option.value).toLowerCase()
    return words.every(function(word) { return name.indexOf(word) >= 0 })
  })
}

if (typeof module !== "undefined") module.exports = { filter: filter }
