import { useNavigate } from "react-router"
import type { ListColumn } from "@/components/list-controls"
import { ListPage } from "@/components/list-page"
import { adminProjectsQuery } from "@/lib/api/queries"
import type { AdminProjectResponse } from "@/lib/api/types"
import { createdColumn, ProjectNameCell } from "@/features/projects"

const contentsLabel = (p: AdminProjectResponse) =>
  `${p.run_count} runs · ${p.report_count} reports · ${p.session_count} chats`

const PROJECT_COLUMNS: ListColumn<AdminProjectResponse>[] = [
  {
    value: "owners",
    label: "Owners",
    className: "hidden md:table-cell",
    cellClassName: "text-sm",
    cell: (p) => p.owners.map((o) => o.username).join(", "),
  },
  {
    value: "members",
    label: "Members",
    className: "hidden md:table-cell",
    cellClassName: "text-sm",
    cell: (p) => p.member_count,
  },
  {
    value: "contents",
    label: "Contents",
    className: "hidden md:table-cell",
    cellClassName: "text-sm text-muted-foreground",
    cell: (p) => contentsLabel(p),
  },
  createdColumn({ className: "hidden lg:table-cell" }),
]

export function ProjectsTab() {
  const navigate = useNavigate()
  return (
    <ListPage
      storageKey="admin:projects"
      query={adminProjectsQuery}
      columns={PROJECT_COLUMNS}
      sort={{ by: "created_at" }}
      noun="project"
      searchPlaceholder="Search projects…"
      primary={{
        header: "Name",
        sortField: "name",
        cell: (p) => <ProjectNameCell project={p} showVisibility />,
      }}
      rowKey={(p) => p.id}
      onRowClick={(p) => navigate(`/projects/${p.id}`)}
      empty={{ title: "No projects on this server." }}
      filteredEmpty="No projects match this filter."
    />
  )
}
