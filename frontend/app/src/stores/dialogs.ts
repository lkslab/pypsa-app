import { create } from "zustand"
import { setViewUsageAction } from "@/lib/api/queries"
import type { SettingsSectionId } from "@/lib/settings-sections"
import type { TabDescriptor } from "@/workspace"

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
  | { kind: "upload-network"; file?: File; projectId?: string }
  | { kind: "delete-network"; projectId: string; path: string; label: string }
  | { kind: "delete-run"; id: string; label: string; admin?: boolean }
  | { kind: "cancel-run"; id: string; label: string }
  | { kind: "delete-report"; id: string; label: string }
  /** The Chart slash item's picker; `insert` replaces the block the item was invoked on, bound to the caller's editor. */
  | { kind: "insert-chart"; projectId: string; insert: (directive: string) => void }
  /** Closing tabs whose edits exist nowhere but memory. `discard` is the close the workspace deferred. */
  | {
      kind: "discard-tab"
      tabs: { key: string; desc: TabDescriptor }[]
      mode: "close" | "closeOthers"
      discard: () => void
    }
  | { kind: "delete-user"; id: string; label: string }
  /** `admin` picks the /admin endpoint and cache, for the same dialog. */
  | { kind: "delete-session"; id: string; label: string; admin?: boolean }
  | { kind: "create-user" }
  | { kind: "reset-password"; id: string; label: string }
  /** Admin-only, billing on: a user's balance, monthly credit, limit and grants. */
  | { kind: "user-wallet"; id: string; label: string }
  /** Admin-only: edit which users may use a compute backend. */
  | { kind: "backend-allowlist"; id: string; label: string }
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

/** What a hosted dialog receives from `AppDialogs`: its request and the close handler. */
export type DialogProps<K extends DialogRequest["kind"]> = {
  request: Extract<DialogRequest, { kind: K }>
  onOpenChange: (open: boolean) => void
}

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

export const openSettings = (section?: SettingsSectionId) =>
  showDialog({ kind: "settings", section })

setViewUsageAction(() => openSettings("usage"))
