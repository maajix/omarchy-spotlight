const assert = require("node:assert/strict")
const fs = require("node:fs")
const test = require("node:test")
const vm = require("node:vm")
const Units = vm.createContext({})
vm.runInContext(fs.readFileSync(require.resolve("../lib/Units.js"), "utf8"), Units)

const related = query => Array.from(Units.related(Units.convert(query), 5), r => r.text)

test("temperature names and their abbreviations convert alike", () => {
  for (const [query, text, detail] of [
    ["100 c to f", "212 °F", "100 °C = 212 °F"],
    ["100 celsius to fahrenheit", "212 °F", "100 °C = 212 °F"],
    ["300 kelvin to celsius", "26.85 °C", "300 K = 26.85 °C"],
    ["0 k to c", "-273.15 °C", "0 K = -273.15 °C"],
    ["-40 f in celsius", "-40 °C", "-40 °F = -40 °C"],
    ["10 c to celsius", "10 °C", "10 °C = 10 °C"],
    ["1 kelvin to k", "1 K", "1 K = 1 K"]
  ]) {
    const result = Units.convert(query)
    assert.equal(result.text, text, query)
    assert.equal(result.detail, detail, query)
    assert.equal(result.family, "temperature", query)
  }
  assert.deepEqual(related("100 celsius to fahrenheit"), ["373.15 K"])
  assert.deepEqual(related("300 kelvin to c"), ["80.33 °F"])
})

test("degree signs, superscripts and the micro sign read as plain unit names", () => {
  for (const [query, text, from, to] of [
    ["20 °c to °f", "68 °F", "c", "f"],
    ["1 m² to cm²", "10 000 cm²", "m2", "cm2"],
    ["2 m³ to l", "2 000 l", "m3", "l"],
    ["5 µm to nm", "5 000 nm", "um", "nm"]
  ]) {
    const result = Units.convert(query)
    assert.equal(result.text, text, query)
    assert.equal(result.from, from, query)
    assert.equal(result.to, to, query)
  }
})
