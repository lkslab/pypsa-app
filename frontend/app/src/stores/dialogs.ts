import { create } from "zustand"
import type { NetworkResponse, ProjectResponse } from "@/lib/api/client"
import type { ProjectMemberKind } from "@/lib/api/queries"
import type { RunForm } from "@/features/runs/run-form"

/**
 * App-level dialogs, so every surface (palette, list page, tool, admin) opens the
 * same one. The request carries its subject, which is what lets the confirm live
 * in a single place instead of once per caller.
 */
export type DialogRequest =
  /** `file` preloads the upload from a drop onto the networks list. */
  | { kind: "uploadNetwork"; file?: File }
  /** `initial` prefills the form, which is what "run it again" is. */
  | { kind: "newRun"; initial?: RunForm }
  | { kind: "renameNetwork"; network: NetworkResponse }
  /** `admin` picks the /admin endpoint and cache, for the same dialog. */
  | { kind: "deleteNetwork"; id: string; label: string; admin?: boolean }
  | { kind: "deleteRun"; id: string; label: string; admin?: boolean }
  | { kind: "cancelRun"; id: string; label: string }
  /** Only the private -> public direction asks; going private again is harmless. */
  | { kind: "publishNetwork"; id: string; label: string }
  | { kind: "publishRun"; id: string; label: string }
  | { kind: "deleteReport"; id: string; label: string }
  /** Closing tabs whose edits exist nowhere but memory. See stores/close-guard.ts. */
  | { kind: "discardTab"; groupId: string; key: string; mode: "close" | "closeOthers" }
  | { kind: "deleteUser"; id: string; label: string }
  | { kind: "createUser" }
  | { kind: "resetPassword"; id: string; label: string }
  | { kind: "createServiceAccount" }
  /** Prefilled with the account's current assignment so the control opens on it. */
  | { kind: "editServiceAccountBackends"; id: string; label: string; backendIds: string[] }
  | { kind: "deleteServiceAccount"; id: string; label: string }
  | { kind: "new-project" }
  /** Adopt a checkout or a `.nc` file on this machine. Local mode only. */
  | { kind: "open-local" }
  /** The project is read by id, so a rename elsewhere cannot leave stale words here. */
  | { kind: "edit-project"; projectId: string }
  | { kind: "delete-project"; projectId: string }
  /** The one attach that hands a private object to a public project, it confirms first. */
  | { kind: "assignToPublicProject"; memberKind: ProjectMemberKind; objectId: string; project: ProjectResponse }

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
