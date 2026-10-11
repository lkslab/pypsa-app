import { create } from "zustand"
import type { NetworkResponse } from "@/lib/api/client"
import type { SettingsSectionId } from "@/lib/settings-sections"

/**
 * App-level dialogs, so every surface (palette, list page, tool, admin) opens the
 * same one. The request carries its subject, which is what lets the confirm live
 * in a single place instead of once per caller.
 */
export type DialogRequest =
  /**
   * `file` preloads the upload from a drop onto the networks list. `projectId`
   * files the new network under that project when opened inside a workspace.
   * Omitted otherwise, the dialog creates a project of its own to import into.
   */
  | { kind: "uploadNetwork"; file?: File; projectId?: string }
  | { kind: "renameNetwork"; network: NetworkResponse }
  /** `admin` picks the /admin endpoint and cache, for the same dialog. */
  | { kind: "deleteNetwork"; id: string; label: string; admin?: boolean }
  | { kind: "deleteRun"; id: string; label: string; admin?: boolean }
  | { kind: "cancelRun"; id: string; label: string }
  | { kind: "deleteReport"; id: string; label: string }
  /**
   * Report-level: rewrite `network=` on every `::plot` directive at once.
   * `plotNetworks` and `swap` are handed over by the report's own open tab
   * (`ReportEditor`, off its one `useReportDoc` instance) rather than
   * refetched here, so the dialog acts on the exact live editor driving
   * what's on screen, where undo and the existing autosave debounce just work,
   * instead of a second, detached editor of its own.
   */
  | {
      kind: "swapNetwork"
      projectId: string
      plotNetworks: string[]
      swap: (from: string, to: string) => number
    }
  /**
   * The Figure slash item's picker (`slash-items.ts`): `insert` replaces the
   * block the item was invoked on with the chosen bundle's figure node,
   * captured at that call site the same way `swapNetwork`'s `swap` is bound
   * to its own caller's editor.
   */
  /** The Chart slash item's picker; `insert` is bound to the caller's editor like `insertFigure`'s. */
  | { kind: "insertChart"; projectId: string; insert: (chartId: string) => void }
  | { kind: "insertFigure"; projectId: string; insert: (figureId: string) => void }
  /** Closing tabs whose edits exist nowhere but memory. See stores/close-guard.ts. */
  | { kind: "discardTab"; groupId: string; key: string; mode: "close" | "closeOthers" }
  | { kind: "deleteUser"; id: string; label: string }
  /** `admin` picks the /admin endpoint and cache, for the same dialog. */
  | { kind: "deleteSession"; id: string; label: string; admin?: boolean }
  | { kind: "createUser" }
  | { kind: "resetPassword"; id: string; label: string }
  /** Admin-only: edit which users may use a compute backend. */
  | { kind: "backendAllowlist"; id: string; label: string }
  /** Adopt a checkout or a `.nc` file on this machine. Local mode only. */
  | { kind: "open-local" }
  /**
   * The project is read by id, so a rename elsewhere cannot leave stale words
   * here. `tab` picks which of the dialog's tabs opens; omitted, it defaults to
   * "general" for an owner and "members" for anyone else.
   */
  | { kind: "edit-project"; projectId: string; tab?: "general" | "members" }
  | { kind: "delete-project"; projectId: string }
  | { kind: "feedback" }
  /** Omitted, `section` reopens the last one used this session, General at first. */
  | { kind: "settings"; section?: SettingsSectionId }

interface DialogStore {
  open: DialogRequest | null
  show: (dialog: DialogRequest) => void
  close: () => void
}

export const useDialogStore = create<DialogStore>((set) => ({
  open: null,
  show: (open) => set({ open }),
  close: () => set({ open: null }),
}))

export const showDialog = (dialog: DialogRequest) => useDialogStore.getState().show(dialog)

export const openSettings = (section?: SettingsSectionId) => showDialog({ kind: "settings", section })
