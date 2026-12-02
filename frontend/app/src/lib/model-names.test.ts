import { describe, expect, it } from "vitest"
import { modelsTarget, shortNames, splitModelId } from "./model-names"

describe("splitModelId", () => {
  it("splits on the last slash", () => {
    expect(splitModelId("openai/gpt-4o")).toEqual({ prefix: "openai", name: "gpt-4o" })
  })

  it("splits a nested id on its last slash only", () => {
    expect(splitModelId("meta/llama/3.1-70b")).toEqual({ prefix: "meta/llama", name: "3.1-70b" })
  })

  it("has no prefix for an id without a slash", () => {
    expect(splitModelId("gpt-4o")).toEqual({ prefix: "", name: "gpt-4o" })
  })
})

describe("shortNames", () => {
  it("extends two vendors sharing a last segment leftwards until unique", () => {
    expect(shortNames(["openai/gpt-4o", "openrouter/gpt-4o"])).toEqual({
      "openai/gpt-4o": "openai/gpt-4o",
      "openrouter/gpt-4o": "openrouter/gpt-4o",
    })
  })

  it("extends only as far as needed when a shared tail is longer than one segment", () => {
    expect(shortNames(["a/b/x", "a/c/x"])).toEqual({
      "a/b/x": "b/x",
      "a/c/x": "c/x",
    })
  })

  it("leaves ids without a slash as themselves, even under a colliding last segment", () => {
    expect(shortNames(["x", "a/x"])).toEqual({
      x: "x",
      "a/x": "a/x",
    })
  })

  it("leaves a single id in a larger set at its last segment when nothing collides", () => {
    expect(shortNames(["openai/gpt-4o", "openai/o3"])).toEqual({
      "openai/gpt-4o": "gpt-4o",
      "openai/o3": "o3",
    })
  })

  it("returns the last segment for a set of one", () => {
    expect(shortNames(["openai/gpt-4o"])).toEqual({ "openai/gpt-4o": "gpt-4o" })
  })
})

describe("modelsTarget", () => {
  it("opens the Settings dialog at Assistant model when the settings dialog manages models", () => {
    expect(modelsTarget("settings_dialog")).toEqual({ kind: "dialog", section: "assistant-model" })
  })

  it("links a server admin to the Admin > Models tab", () => {
    expect(modelsTarget("admin_page")).toEqual({ kind: "link", to: "/admin/models" })
  })
})
