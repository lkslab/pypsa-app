import type { ReactNode } from "react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { renderHook, waitFor } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { z } from "zod"
import { ApiError } from "@/lib/api/errors"
import type { LayerInstance, LayerType } from "./contract"
import { createRegistry } from "./registry-core"
import { useLayerStates } from "./use-layer-states"

const type: LayerType<object, string> = {
  id: "t",
  label: "t",
  source: z.object({ kind: z.literal("file"), path: z.string() }) as never,
  params: z.strictObject({}),
  load: (source) =>
    ({
      queryKey: ["layer-test", source.path],
      queryFn: async () => {
        if (source.path === "boom") throw new Error("boom")
        if (source.path === "filling")
          throw new ApiError(409, "", { state: "filling", path: "a.nc" })
        if (source.path === "slow") return new Promise<string>(() => {})
        return `data:${source.path}`
      },
      retry: false,
    }) as never,
  build: () => {
    throw new Error("unused")
  },
}
const registry = createRegistry([type])
const inst = (id: string, path: string): LayerInstance => ({
  id,
  type: "t",
  source: { kind: "file", path } as never,
  params: {},
  visible: true,
})

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient()
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

describe("useLayerStates", () => {
  it("maps data to ready, errors to state text and the rest to pending", async () => {
    const instances = [inst("a", "ok"), inst("b", "boom"), inst("c", "filling"), inst("d", "slow")]
    const { result } = renderHook(
      () => useLayerStates(registry, instances, { projectId: "p", version: undefined }),
      { wrapper },
    )
    await waitFor(() => {
      expect(result.current.a!.kind).toBe("ready")
      expect(result.current.b!.kind).toBe("state")
      expect(result.current.c!.kind).toBe("state")
    })
    expect(result.current.a).toEqual({ kind: "ready", data: "data:ok" })
    expect(result.current.b).toMatchObject({ text: "boom" })
    expect(result.current.c).toMatchObject({ text: "Fetching a.nc to the hub", code: "filling" })
    expect(result.current.d).toEqual({ kind: "pending" })
  })
})
