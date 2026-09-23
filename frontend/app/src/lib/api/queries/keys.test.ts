/**
 * Every factory's output pinned to the literal array queries.ts used to write
 * inline. A key's shape changing silently breaks invalidation elsewhere, so
 * each shape is asserted once, in one place.
 */
import { describe, expect, it } from "vitest"
import { keys } from "./keys"

describe("keys", () => {
  it("matches the literal array each factory replaces", () => {
    expect(keys.version()).toEqual(["version"])

    expect(keys.networks()).toEqual(["networks"])
    expect(keys.networksList({ limit: 10 })).toEqual(["networks", { limit: 10 }])
    expect(keys.network("n1")).toEqual(["network", "n1"])
    expect(keys.components("n1", "generators", { limit: 10 })).toEqual([
      "components",
      "n1",
      "generators",
      { limit: 10 },
    ])
    expect(keys.mapGeo("n1", "AC")).toEqual(["map-geo", "n1", "AC"])
    expect(keys.mapGeo("n1", undefined)).toEqual(["map-geo", "n1", ""])
    expect(keys.mapMetrics("n1", "AC")).toEqual(["map-metrics", "n1", "AC"])
    expect(keys.mapMetrics("n1", undefined)).toEqual(["map-metrics", "n1", ""])
    expect(keys.mapFrames("n1", "AC", "D", { start: "a", end: "b" })).toEqual([
      "map-frames",
      "n1",
      "AC",
      "D",
      "a",
      "b",
    ])
    expect(keys.mapFrames("n1", undefined, undefined, null)).toEqual(["map-frames", "n1", "", "", "", ""])

    expect(keys.mapSnapshots("n1")).toEqual(["map-snapshots", "n1"])
    expect(keys.mapSnapshots(undefined)).toEqual(["map-snapshots", undefined])

    expect(keys.mapSources("n1")).toEqual(["map-sources", "n1"])
    expect(keys.mapSources(undefined)).toEqual(["map-sources", undefined])

    expect(keys.mapValues("n1", "Generator", "p_nom", "D", { start: "a", end: "b" })).toEqual([
      "map-values",
      "n1",
      "Generator",
      "p_nom",
      "D",
      "a",
      "b",
    ])
    expect(keys.mapValues("n1", undefined, undefined, undefined, null)).toEqual([
      "map-values",
      "n1",
      "",
      "",
      "",
      "",
      "",
    ])
    expect(keys.mapValues("n1", "Generator", "p_nom", "D", { start: "a", end: "b" })).not.toEqual(
      keys.mapValues("n1", "Generator", "p_nom", "snapshot", { start: "a", end: "b" }),
    )
    expect(keys.mapValues("n1", "Generator", "p_nom", "snapshot", { start: "a", end: "b" })).not.toEqual(
      keys.mapValues("n1", "Generator", "p_nom", "snapshot", { start: "c", end: "d" }),
    )

    expect(keys.projects()).toEqual(["projects"])
    expect(keys.projectsList({ limit: 10 })).toEqual(["projects", { limit: 10 }])
    expect(keys.project("p1")).toEqual(["project", "p1"])
    expect(keys.projectRoot()).toEqual(["project"])
    expect(keys.projectContents("p1")).toEqual(["project", "p1", "contents"])
    expect(keys.projectWorkdir("p1", "a/b")).toEqual(["project", "p1", "workdir", "a/b"])
    expect(keys.projectWorkdirRoot("p1")).toEqual(["project", "p1", "workdir"])
    expect(keys.projectDiff("p1")).toEqual(["project", "p1", "diff"])
    expect(keys.projectDiffFile("p1", "a.yaml", "h1", "h2")).toEqual([
      "project",
      "p1",
      "diff-file",
      "a.yaml",
      "h1",
      "h2",
    ])
    expect(keys.projectConfigDeviations("p1", "config.yaml")).toEqual([
      "project",
      "p1",
      "config-deviations",
      "config.yaml",
    ])
    expect(keys.projectMembers("p1")).toEqual(["project", "p1", "members"])
    expect(keys.memberLookup("p1", "ali")).toEqual(["project", "p1", "members", "lookup", "ali"])

    expect(keys.fsBrowse("/tmp")).toEqual(["fs-browse", "/tmp"])

    expect(keys.reports()).toEqual(["reports"])
    expect(keys.allReports("q")).toEqual(["reports", "all", "q"])
    expect(keys.allReports(undefined)).toEqual(["reports", "all", null])
    expect(keys.report("r1")).toEqual(["report", "r1"])

    expect(keys.runs()).toEqual(["runs"])
    expect(keys.runsList({ limit: 10 })).toEqual(["runs", { limit: 10 }])
    expect(keys.run("r1")).toEqual(["run", "r1"])
    expect(keys.runJobs("r1")).toEqual(["run", "r1", "jobs"])
    expect(keys.runConfig("r1")).toEqual(["run-config", "r1"])
    expect(keys.runConfigDeviations("r1")).toEqual(["run", "r1", "config-deviations"])
    expect(keys.backends()).toEqual(["backends"])

    expect(keys.tasks()).toEqual(["tasks"])

    expect(keys.adminNetworks()).toEqual(["admin", "networks"])
    expect(keys.adminNetworksList({ limit: 10 })).toEqual(["admin", "networks", { limit: 10 }])
    expect(keys.adminRuns()).toEqual(["admin", "runs"])
    expect(keys.adminRunsList({ limit: 10 })).toEqual(["admin", "runs", { limit: 10 }])
    expect(keys.adminUsers()).toEqual(["admin", "users"])
    expect(keys.adminBackends()).toEqual(["admin", "backends"])
    expect(keys.adminProjects()).toEqual(["admin", "projects"])
    expect(keys.adminProjectsList({ limit: 10 })).toEqual(["admin", "projects", { limit: 10 }])

    expect(keys.agentSessions()).toEqual(["agent-sessions"])
    expect(keys.agentSessionsList("q")).toEqual(["agent-sessions", "q"])
    expect(keys.agentSessionsList(undefined)).toEqual(["agent-sessions", null])
    expect(keys.agentSession("s1")).toEqual(["agent-sessions", "detail", "s1"])
    expect(keys.agentMessages("s1")).toEqual(["agent-messages", "s1"])

    expect(keys.agentLLMSettings()).toEqual(["settings", "agent-llm"])
  })
})
