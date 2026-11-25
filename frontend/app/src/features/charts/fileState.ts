import type { DoorErrorBody } from "@/lib/api/workdir-download"

/** What a file's door state says, shared with the surfaces that show it outside a chart frame. */
export function fileStateText(state: DoorErrorBody): string {
  const path = state.path ?? "the file"
  const message: Record<string, string> = {
    filling: `Fetching ${path} to the hub`,
    remote: `${path} is on the compute backend; ask the assistant to fetch it`,
    live: `A run is live; ${path} is not settled`,
    too_large: `${path} is too large to bring to the hub`,
    missing: `${path} not found`,
  }
  return message[state.state] ?? state.detail
}
