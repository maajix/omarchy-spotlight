const assert = require("node:assert/strict")
const test = require("node:test")
const NaturalTime = require("../lib/NaturalTime.js")

const at = hour => new Date(2026, 8, 19, hour, 0, 0)
const pad = n => ("0" + n).slice(-2)
const stamp = d => d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate())
  + " " + pad(d.getHours()) + ":" + pad(d.getMinutes())

function check(cases) {
  for (const [text, now, start, label] of cases) {
    const when = NaturalTime.parseWhen(text, now)
    assert.ok(when, text)
    assert.equal(stamp(when.at), start, text)
    assert.equal(when.label, label, text)
  }
}

test("a clock with no day is its next occurrence, a passed morning hour trying pm first", () => {
  check([
    ["9:30", at(10), "2026-09-19 21:30", "today at 21:30"],
    ["9:30", at(22), "2026-09-20 21:30", "tomorrow at 21:30"],
    ["3:30", at(14), "2026-09-19 15:30", "today at 15:30"],
    ["15:30", at(10), "2026-09-19 15:30", "today at 15:30"],
    ["9am", at(10), "2026-09-20 09:00", "tomorrow at 09:00"],
    ["11am", at(10), "2026-09-19 11:00", "today at 11:00"],
    ["12am", at(10), "2026-09-20 00:00", "tomorrow at 00:00"],
    ["12pm", at(10), "2026-09-19 12:00", "today at 12:00"],
    ["at 3", at(14), "2026-09-19 15:00", "today at 15:00"],
    ["at 3pm", at(16), "2026-09-20 15:00", "tomorrow at 15:00"],
    ["at 9:15", at(22), "2026-09-20 21:15", "tomorrow at 21:15"],
    ["at 12", at(10), "2026-09-19 12:00", "today at 12:00"],
    ["today at 9", at(10), "2026-09-19 21:00", "today at 21:00"],
    ["tonight at 9", at(10), "2026-09-19 21:00", "today at 21:00"]
  ])
})

test("a named day keeps its clock as written", () => {
  check([
    ["tomorrow at 9", at(10), "2026-09-20 09:00", "tomorrow at 09:00"],
    ["friday 9am", at(10), "2026-09-25 09:00", "Fri at 09:00"],
    ["tomorrow 15:30", at(10), "2026-09-20 15:30", "tomorrow at 15:30"],
    ["next wed at 8", at(10), "2026-09-23 08:00", "Wed at 08:00"]
  ])
})

test("labels say today or tomorrow, a weekday within the week, then the date", () => {
  check([
    ["tonight", at(10), "2026-09-19 20:00", "today at 20:00"],
    ["in 3 days", at(10), "2026-09-22 10:00", "Tue"],
    ["monday", at(10), "2026-09-21 09:00", "Mon"],
    ["25 dec at 18:00", at(10), "2026-12-25 18:00", "25 Dec at 18:00"],
    ["1 mar 2027", at(10), "2027-03-01 09:00", "1 Mar 2027"]
  ])
})

test("a clock without a day carries the hour as written for a day phrase to take", () => {
  for (const [text, now, floating, hour, minute] of [
    ["9:30", at(10), true, 9, 30], ["3:30", at(14), true, 3, 30], ["at 3pm", at(14), true, 15, 0],
    ["at noon", at(14), true, 12, 0], ["today at 9", at(10), false, 9, 0]
  ]) {
    const when = NaturalTime.parseWhen(text, now)
    assert.equal(when.floating, floating, text)
    assert.equal(when.hour, hour, text)
    assert.equal(when.minute, minute, text)
  }
  assert.equal(NaturalTime.parseWhen("25:00", at(10)), null)
})
