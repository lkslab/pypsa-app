/**
 * The projects domain's public surface is the routed list page, the workdir
 * tree, and the new-project hook. The project dialogs and the shell's
 * project confirm stay off this barrel, reached only through the shell's own
 * dynamic import() (shell/AppDialogs.tsx), so that lazy chunk keeps splitting.
 */
export { default as ProjectsListPage } from "./ProjectsListPage"
export { RowAnswer, WorkdirTree, type Answer } from "./WorkdirTree"
export { useNewProject } from "./new-project"
export { createdColumn } from "./columns"
export { ProjectNameCell } from "./ProjectNameCell"
