import { useMemo } from "react"
import { ScrollArea } from "@/components/ui/scroll-area"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { DetailSkeleton } from "@/components/skeletons"
import { useRunJobs } from "@/lib/api/queries"
import type { RunJob } from "@/lib/api/types"
import { DataCard } from "./DataCard"
import { useDataFiles } from "./data-card-model"
import { buildRows, producedFiles } from "./timeline-model"

/** A network before its listing says so: a .nc under a networks/ directory. */
const looksLikeNetwork = (path: string) => path.endsWith(".nc") && path.includes("/networks/")

/** The run's produced files from the job graph, last stage first, networks leading each stage. */
export function OutputsTab({
  projectId,
  runId,
  live,
  onOpenJob,
}: {
  projectId: string
  runId: string
  live: boolean
  onOpenJob: (snakemakeJobId: number) => void
}) {
  const { data, isPending } = useRunJobs(runId, live)
  const jobs: RunJob[] = useMemo(() => data?.jobs ?? [], [data])
  const stages = useMemo(() => producedFiles(jobs), [jobs])
  const paths = useMemo(() => stages.flatMap((s) => s.paths.map((p) => p.path)), [stages])
  const files = useDataFiles(projectId, paths, { jobs, live })
  const fileByPath = useMemo(() => new Map(files.map((f) => [f.path, f])), [files])
  const labels = useMemo(() => new Map(buildRows(jobs).map((r) => [r.depth, r.label])), [jobs])

  if (isPending) return <DetailSkeleton />
  if (stages.length === 0) {
    return (
      <div className="p-4">
        <Empty className="flex-none border-0">
          <EmptyHeader>
            <EmptyTitle>{live ? "No output files yet" : "No output files"}</EmptyTitle>
            <EmptyDescription>
              {live
                ? "Files appear here as jobs produce them."
                : "This run produced no output files."}
            </EmptyDescription>
          </EmptyHeader>
        </Empty>
      </div>
    )
  }
  return (
    <ScrollArea className="h-full">
      <div className="flex flex-col gap-6 p-4">
        {stages.map((stage) => {
          const cards = stage.paths
            .map((p) => fileByPath.get(p.path)!)
            .sort(
              (a, b) =>
                Number(b.kind === "network" || looksLikeNetwork(b.path)) -
                  Number(a.kind === "network" || looksLikeNetwork(a.path)) ||
                a.path.localeCompare(b.path),
            )
          return (
            <section key={stage.depth}>
              <h3 className="mb-2 font-mono text-sm font-medium">{labels.get(stage.depth)}</h3>
              <div className="flex flex-wrap gap-3">
                {cards.map((file) => (
                  // The peek's card width.
                  <div key={file.path} className="w-40 shrink-0">
                    <DataCard
                      file={file}
                      runId={runId}
                      projectId={projectId}
                      onOpenProducer={onOpenJob}
                    />
                  </div>
                ))}
              </div>
            </section>
          )
        })}
      </div>
    </ScrollArea>
  )
}
