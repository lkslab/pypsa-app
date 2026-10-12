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

    expect(keys.projectNetworks("p1")).toEqual(["project-networks", "p1"])
    expect(keys.networkData("p1", "a/b.record")).toEqual(["network-data", "p1", "a/b.record"])
    expect(keys.networkDetail("p1", "a/b.record")).toEqual(["network-data", "p1", "a/b.record", "detail"])
    expect(keys.plot("line", "p1", "a/b.record", { x: "y" })).toEqual([
      ...keys.networkData("p1", "a/b.record"),
      "plot",
      "line",
      { x: "y" },
    ])
    expect(keys.projectNetworkData("p1")).toEqual(["network-data", "p1"])
    expect(keys.components("p1", "n1", "generators", { limit: 10 })).toEqual([
      "network-data",
      "p1",
      "n1",
      "components",
      "generators",
      { limit: 10 },
    ])
    expect(keys.mapGeo("p1", "n1", "AC")).toEqual(["network-data", "p1", "n1", "map-geo", "AC"])
    expect(keys.mapGeo("p1", "n1", undefined)).toEqual(["network-data", "p1", "n1", "map-geo", ""])
    expect(keys.mapMetrics("p1", "n1", "AC")).toEqual(["network-data", "p1", "n1", "map-metrics", "AC"])
    expect(keys.mapMetrics("p1", "n1", undefined)).toEqual(["network-data", "p1", "n1", "map-metrics", ""])
    expect(keys.mapFrames("p1", "n1", "AC", "D", { start: "a", end: "b" })).toEqual([
      "network-data",
      "p1",
      "n1",
      "map-frames",
      "AC",
      "D",
      "a",
      "b",
    ])
    expect(keys.mapFrames("p1", "n1", undefined, undefined, null)).toEqual([
      "network-data",
      "p1",
      "n1",
      "map-frames",
      "",
      "",
      "",
      "",
    ])

    expect(keys.mapSnapshots("p1", "n1")).toEqual(["network-data", "p1", "n1", "map-snapshots"])
    expect(keys.mapSources("p1", "n1")).toEqual(["network-data", "p1", "n1", "map-sources"])
    expect(keys.mapSources("p1", undefined)).toEqual(["network-data", "p1", undefined, "map-sources"])

    expect(keys.mapValues("p1", "n1", "Generator", "p_nom", "D", { start: "a", end: "b" })).toEqual([
      "network-data",
      "p1",
      "n1",
      "map-values",
      "Generator",
      "p_nom",
      "D",
      "a",
      "b",
    ])
    expect(keys.mapValues("p1", "n1", undefined, undefined, undefined, null)).toEqual([
      "network-data",
      "p1",
      "n1",
      "map-values",
      "",
      "",
      "",
      "",
      "",
    ])
    expect(keys.mapValues("p1", "n1", "Generator", "p_nom", "D", { start: "a", end: "b" })).not.toEqual(
      keys.mapValues("p1", "n1", "Generator", "p_nom", "snapshot", { start: "a", end: "b" }),
    )
    expect(keys.mapValues("p1", "n1", "Generator", "p_nom", "snapshot", { start: "a", end: "b" })).not.toEqual(
      keys.mapValues("p1", "n1", "Generator", "p_nom", "snapshot", { start: "c", end: "d" }),
    )

    expect(keys.projects()).toEqual(["projects"])
    expect(keys.projectsList({ limit: 10 })).toEqual(["projects", { limit: 10 }])
    expect(keys.project("p1")).toEqual(["project", "p1"])
    expect(keys.projectRoot()).toEqual(["project"])
    expect(keys.projectContents("p1")).toEqual(["project", "p1", "contents"])
    expect(keys.projectWorkdir("p1", "a/b")).toEqual(["project", "p1", "workdir", "a/b"])
    expect(keys.projectWorkdirRoot("p1")).toEqual(["project", "p1", "workdir"])
    expect(keys.projectMembers("p1")).toEqual(["project", "p1", "members"])
    expect(keys.memberLookup("p1", "ali")).toEqual(["project", "p1", "members", "lookup", "ali"])

    expect(keys.fsBrowse("/tmp")).toEqual(["fs-browse", "/tmp"])

    expect(keys.reports()).toEqual(["reports"])
    expect(keys.allReports("q")).toEqual(["reports", "all", "q"])
    expect(keys.allReports(undefined)).toEqual(["reports", "all", null])
    expect(keys.report("r1")).toEqual(["report", "r1"])
    expect(keys.reportOutputs("r1")).toEqual(["report", "r1", "outputs"])

    expect(keys.runs()).toEqual(["runs"])
    expect(keys.runsList({ limit: 10 })).toEqual(["runs", { limit: 10 }])
    expect(keys.run("r1")).toEqual(["run", "r1"])
    expect(keys.runJobs("r1")).toEqual(["run", "r1", "jobs"])
    expect(keys.runConfig("r1")).toEqual(["run-config", "r1"])
    expect(keys.runConfigDeviations("r1")).toEqual(["run", "r1", "config-deviations"])
    expect(keys.backends()).toEqual(["backends"])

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
