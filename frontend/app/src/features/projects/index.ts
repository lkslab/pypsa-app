/**
 * The projects domain's public surface is the routed list page, the
 * assign-project pieces other domains embed, the workdir tree, and the
 * project data hooks. The project dialogs and the shell's project confirm
 * stay off this barrel, reached only through the shell's own dynamic
 * import() (AppDialogs.tsx), so that lazy chunk keeps splitting.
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
