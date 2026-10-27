/**
 * The workspace's tab title, mounted beside UrlSync. UrlSync owns the URL, this
 * owns document.title: the focused group's active tab over the project name.
 */
import { useParams } from "react-router"
import { useDocumentTitle } from "@/lib/document-title"
import { basename } from "@/lib/format"
import { knowledgeTitle } from "@/features/assistant"
import { useProject, useProjectNetwork, useReport, useRun } from "@/lib/api/queries"
import { runLabel } from "@/lib/run-label"
import { activeEntry, focusedGroup, useTabStore } from "@/stores/tabs"

export function WorkspaceTitle(): null {
  const { projectId } = useParams()
  const { data: project } = useProject(projectId)
  const desc = useTabStore((s) => activeEntry(focusedGroup(s))?.desc)
  const network = useProjectNetwork(projectId, desc?.kind === "network" ? desc.path : undefined)
  const { data: report } = useReport(desc?.kind === "report" ? desc.reportId : undefined)
  const { data: run } = useRun(desc?.kind === "run" ? desc.runId : undefined)

  // The tab strip's own names, minus its "…". An unnamed tab leaves the title
  // to the project rather than announcing that something is loading.
  const tabName =
    desc?.kind === "network"
      ? network?.name
      : desc?.kind === "report"
        ? report?.name
        : desc?.kind === "run"
          ? run && runLabel(run.configfile, run.workflow)
          : desc?.kind === "file"
              ? basename(desc.path)
              : desc?.kind === "context"
                ? "Context"
                : desc?.kind === "ranking"
                  ? "Figure ranking"
                : desc?.kind === "knowledge"
                  ? knowledgeTitle(desc.path)
                  : desc?.kind === "planned"
                    ? "Planned run"
                    : undefined

  useDocumentTitle(tabName ? [tabName, project?.name].filter(Boolean).join(" · ") : project?.name)
  return null
}
