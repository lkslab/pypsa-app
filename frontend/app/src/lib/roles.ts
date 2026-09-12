/**
 * The project membership role every project-bearing response carries as
 * `effective_role`. Every write control in the app derives from it rather than
 * from an owner-username comparison, the server is the one source of the role.
 */
import type { components } from "@/lib/api/schema"

export type ProjectRole = components["schemas"]["ProjectRole"]

/** Rename, delete, cancel, upload, promote, report edit, session start. */
export const canEdit = (role: ProjectRole): boolean => role === "editor" || role === "owner"

/** Project rename, the instance-visible switch, project delete. */
export const canOwn = (role: ProjectRole): boolean => role === "owner"

export const ROLE_LABEL: Record<ProjectRole, string> = {
  owner: "Owner",
  editor: "Editor",
  viewer: "Viewer",
}
