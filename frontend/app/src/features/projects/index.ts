/**
 * The projects domain's public surface: the routed list page, the assign-project
 * pieces other domains embed, the workdir tree, the project data hooks, and the
 * shell's project dialogs/confirms.
 */
export { default as ProjectsListPage } from "./ProjectsListPage"
export { AssignProjectMenu, AssignProjectItems, ProjectCell } from "./AssignProjectMenu"
export { WorkdirTree } from "./WorkdirTree"
export {
  NO_PROJECT,
  useProjectLookup,
  useOwnProjects,
  useProjectFacetOptions,
  reachLabel,
} from "./data"
export {
  NewProjectDialog,
  OpenLocalDialog,
  EditProjectDialog,
  DeleteProjectDialog,
} from "./dialogs"
export { AssignToPublicProjectConfirm } from "./confirms"
