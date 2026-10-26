import { describe, expect, it } from "vitest"
import { repoName, runLabel } from "./run-label"

describe("repoName", () => {
  it("takes the last non-empty path segment", () => {
    expect(repoName("https://github.com/PyPSA/pypsa-eur")).toBe("pypsa-eur")
  })

  it("strips a trailing .git", () => {
    expect(repoName("https://github.com/PyPSA/pypsa-eur.git")).toBe("pypsa-eur")
  })

  it("ignores a trailing slash", () => {
    expect(repoName("https://github.com/PyPSA/pypsa-eur/")).toBe("pypsa-eur")
  })
})

describe("runLabel", () => {
  it("prefers the config basename", () => {
    expect(runLabel("config/test/config.validator.yaml", "https://github.com/PyPSA/pypsa-eur")).toBe(
      "config.validator.yaml",
    )
  })

  it("falls back to the repo name when configfile is null", () => {
    expect(runLabel(null, "https://github.com/PyPSA/pypsa-eur.git")).toBe("pypsa-eur")
  })

  it("falls back to the repo name when configfile is empty", () => {
    expect(runLabel("", "https://github.com/PyPSA/pypsa-eur")).toBe("pypsa-eur")
  })

  it("falls back to the repo name when configfile is undefined", () => {
    expect(runLabel(undefined, "https://github.com/PyPSA/pypsa-eur")).toBe("pypsa-eur")
  })

  it("numbers a study's bundle run by its submission, not its shared config.yaml", () => {
    expect(runLabel(".pypsa-app/sessions/743517b8-70d2/runs/6/config.yaml", "x")).toBe("Run 6")
    expect(runLabel("config/config.yaml", "x")).toBe("config.yaml")
  })
})
