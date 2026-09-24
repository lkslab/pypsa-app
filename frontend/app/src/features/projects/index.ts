/**
 * The projects domain's public surface is the routed list page, the workdir
 * tree, and the project data hooks. The project dialogs and the shell's
 * project confirm stay off this barrel, reached only through the shell's own
 * dynamic import() (AppDialogs.tsx), so that lazy chunk keeps splitting. The
 * file chooser is shared with the networks dialog, which imports a file the
 * same way a project imports a folder.
 */
export { default as ProjectsListPage } from "./ProjectsListPage"
export { WorkdirTree } from "./WorkdirTree"
export { ProjectCell } from "./ProjectCell"
export { useProjectLookup, useProjectFacetOptions } from "./data"
export { useNewProject } from "./new-project"
export { FileChooser, type ChooserPick } from "./FileChooser"
