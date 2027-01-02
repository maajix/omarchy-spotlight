const assert = require("node:assert/strict")
const test = require("node:test")
const Choices = require("../lib/Choices.js")

test("typed words narrow a menu, in any order and case", () => {
  const options = [{ value: "", label: "CLI default" }, { value: "go/deepseek-v4.1-flash", label: "go/deepseek-v4.1-flash" },
    { value: "go/deepseek-v4-pro", label: "go/deepseek-v4-pro" }, { value: "a/opus", label: "Opus" }]
  const found = text => Choices.filter(options, text).map(option => option.label)
  assert.deepEqual(found(""), options.map(option => option.label))
  assert.deepEqual(found("DeepSeek"), ["go/deepseek-v4.1-flash", "go/deepseek-v4-pro"])
  assert.deepEqual(found(" flash deep "), ["go/deepseek-v4.1-flash"])
  assert.deepEqual(found("a/op"), ["Opus"])
  assert.deepEqual(found("[x"), [])
})
