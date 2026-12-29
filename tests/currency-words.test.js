const assert = require("node:assert/strict")
const test = require("node:test")
const Currency = require("../lib/Currency.js")

test("without a named target, a lowercase code or pounds inside a sum stays a word", () => {
  for (const text of ["5 all + 3 pen", "2 pounds + 3 pounds", "23 eur + 43 jpy", "2 cup + 3 EUR",
    "2 Pound + 3 EUR"]) assert.equal(Currency.parse(text), null, text)
  for (const [text, key] of [["5 all + 3 pen to EUR", "ALL/EUR|PEN/EUR"],
    ["2 pounds + 3 pounds to EUR", "GBP/EUR"], ["2 CUP + 3 EUR", "CUP/CUP|EUR/CUP"],
    ["2 euro + 3 yen", "EUR/EUR|JPY/EUR"]]) assert.equal(Currency.parse(text).key, key, text)
})

test("with only a default target, a mixed-case code is a word but an alias is money", () => {
  for (const text of ["2 Cup", "10 Pounds"]) assert.equal(Currency.parse(text, "USD"), null, text)
  for (const [text, key] of [["2 CUP", "CUP/USD"], ["10 euro", "EUR/USD"], ["10 Yen", "JPY/USD"]])
    assert.equal(Currency.parse(text, "USD").key, key, text)
})
