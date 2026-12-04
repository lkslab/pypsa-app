/**
 * The write hooks' refresh order: an assistant connection write refreshes the
 * model table (which syncs the catalogue and seeds the default model) before
 * the capability is refetched.
 */
import { act, waitFor } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import type { SettingField } from "@/lib/api/types"
import { recordInvalidations, renderAppHook } from "@/test/query-harness"
import { authKeys } from "./auth"
import { settingsKeys, useResetSetting, useWriteSetting } from "./settings"

const field = (name: string): SettingField => ({
  name,
  label: name,
  env_var: `PYPSA_APP_${name.toUpperCase()}`,
  category: "Assistant",
  description: "",
  control: "string",
  options: null,
  nullable: true,
  editable: "live",
  scope: "both",
  source: "override",
  value: "x",
  default: null,
  is_set: true,
  locked: false,
  pending_restart: false,
})

const MODELS_PATH = "/api/v1/settings/agent-models"
const VERSION_PATH = "/api/v1/version/"
const BASE_PATH = "/api/v1/settings/instance/agent_llm_base_url"

/** Paths requested from now on, in order, as the stub records them. */
function requestsSince(stub: { requests: { path: string }[] }, from: number) {
  return stub.requests.slice(from).map((r) => r.path)
}

describe("settings write hooks", () => {
  it.each([
    [
      "write",
      () => useWriteSetting(),
      (h: ReturnType<typeof useWriteSetting>) =>
        h.mutateAsync({ name: "agent_llm_base_url", value: "https://x.test/v1" }),
    ],
    [
      "reset",
      () => useResetSetting(),
      (h: ReturnType<typeof useResetSetting>) => h.mutateAsync("agent_llm_base_url"),
    ],
  ] as const)(
    "%s requests the agent models refresh before the version, with no models query cached",
    async (_label, hook, run) => {
      const { result, client, stub } = renderAppHook(hook as never)
      stub.route(BASE_PATH, field("agent_llm_base_url"))
      stub.route(MODELS_PATH, { models: [], error: null, bootstrap_refusal: null })
      await waitFor(() => expect(stub.requests.some((r) => r.path === VERSION_PATH)).toBe(true))
      expect(client.getQueryData(settingsKeys.agentModels())).toBeUndefined()
      const from = stub.requests.length

      await act(() => (run as (h: unknown) => Promise<unknown>)(result.current))
      await waitFor(() => expect(requestsSince(stub, from)).toContain(VERSION_PATH))
      const paths = requestsSince(stub, from)
      expect(paths.indexOf(MODELS_PATH)).toBeGreaterThan(-1)
      expect(paths.indexOf(MODELS_PATH)).toBeLessThan(paths.indexOf(VERSION_PATH))
      expect(stub.requests.find((r) => r.path === MODELS_PATH)?.url).toContain("refresh=true")
    },
  )

  it("still refetches the version when the models refresh fails", async () => {
    const { result, stub } = renderAppHook(() => useWriteSetting())
    stub.route(BASE_PATH, field("agent_llm_base_url"))
    stub.route(MODELS_PATH, { detail: "boom" }, 500)
    await waitFor(() => expect(stub.requests.some((r) => r.path === VERSION_PATH)).toBe(true))
    const from = stub.requests.length
    await act(() =>
      result.current.mutateAsync({ name: "agent_llm_base_url", value: "https://x.test/v1" }),
    )
    await waitFor(() => expect(requestsSince(stub, from)).toContain(VERSION_PATH))
    expect(requestsSince(stub, from).indexOf(MODELS_PATH)).toBeLessThan(
      requestsSince(stub, from).indexOf(VERSION_PATH),
    )
  })

  it("refreshes nothing for the assistant when the caller defers the sync", async () => {
    const { result, stub } = renderAppHook(() => useWriteSetting())
    stub.route(BASE_PATH, field("agent_llm_base_url"))
    await act(() =>
      result.current.mutateAsync({
        name: "agent_llm_base_url",
        value: "https://x.test/v1",
        deferSync: true,
      }),
    )
    expect(stub.requests.some((r) => r.path === MODELS_PATH)).toBe(false)
  })

  it("invalidates the version at once for a non-assistant setting", async () => {
    const { result, client, stub } = renderAppHook(() => useWriteSetting())
    stub.route("/api/v1/settings/instance/other", field("other"))
    const seen = recordInvalidations(client)
    await act(() => result.current.mutateAsync({ name: "other", value: "y" }))
    expect(seen).toEqual([authKeys.version()])
    expect(stub.requests.some((r) => r.path === MODELS_PATH)).toBe(false)
  })
})
