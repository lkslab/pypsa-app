import { ScrollArea } from "@/components/ui/scroll-area"
import { Empty, InfoRow, Row, Section } from "@/components/list-rows"
import { useNetwork, useRun } from "@/lib/api/queries"
import { formatBytes, formatDate } from "@/lib/format"
import { componentCounts, getComponentSpec, orderComponents } from "@/lib/registry/components"
import type { NetworkResponse } from "@/lib/api/client"
import { revealTool } from "@/stores/docks"
import { setFocusedTabState, useFocusedTab } from "@/stores/tabs"

function ComponentList({ network }: { network: NetworkResponse | undefined }) {
  const active = useFocusedTab()
  const activeComponent = typeof active?.state.component === "string" ? active.state.component : null

  const counts = componentCounts(network?.components_count) ?? {}
  const present = orderComponents(Object.keys(counts).filter((k) => counts[k] > 0))

  if (present.length === 0) return <Empty>No components</Empty>

  return (
    <>
      {present.map((name) => {
        const spec = getComponentSpec(name)
        return (
          <Row
            key={name}
            active={activeComponent === name}
            onClick={() =>
              // Always land on the rows: on the map a bare component filter has
              // nothing to show, so the click would look like it did nothing.
              setFocusedTabState({ component: name, row: null, view: "tables" })
            }
            icon={<spec.icon className="size-3.5 shrink-0 text-muted-foreground" />}
            label={spec.label}
            trailing={<span className="text-[11px] tabular-nums text-muted-foreground">{counts[name]}</span>}
          />
        )
      })}
    </>
  )
}

function NetworkInfo({ network }: { network: NetworkResponse | undefined }) {
  if (!network) return <Empty>No network loaded</Empty>
  const dims = network.dimensions
  return (
    <>
      <InfoRow label="Name" value={network.name ?? network.filename} />
      <InfoRow label="File" value={network.filename} />
      <InfoRow label="Size" value={formatBytes(network.file_size)} />
      <InfoRow label="Imported" value={formatDate(network.created_at)} />
      {dims && (
        <>
          <InfoRow label="Snapshots" value={String(dims.timesteps.count)} />
          <InfoRow label="Periods" value={String(dims.periods.count)} />
          <InfoRow label="Scenarios" value={String(dims.scenarios.count)} />
        </>
      )}
      {network.file_missing && <div className="px-5 py-1 text-[13px] text-destructive">Source file is missing</div>}
    </>
  )
}

function NetworkOutline({ networkId }: { networkId: string }) {
  const { data: network } = useNetwork(networkId)
  return (
    <>
      <Section id="components" title="Components">
        <ComponentList network={network} />
      </Section>
      <Section id="info" title="Network info">
        <NetworkInfo network={network} />
      </Section>
    </>
  )
}

function RunOutline({ runId }: { runId: string }) {
  const { data: run } = useRun(runId)
  if (!run) return <Empty>Loading…</Empty>
  return (
    <Section id="run-info" title="Run">
      <InfoRow label="Workflow" value={run.workflow} />
      <InfoRow label="Status" value={run.status} />
      <InfoRow label="Backend" value={run.backend.name} />
      <InfoRow label="Ref" value={run.git_sha?.slice(0, 8) ?? run.git_ref ?? "default"} />
      <InfoRow label="Started" value={formatDate(run.created_at)} />
      <InfoRow label="Jobs" value={`${run.jobs_finished ?? 0} / ${run.total_job_count ?? "?"}`} />
    </Section>
  )
}

/** The Outline follows the active tab, like VS Code's outline follows the editor. */
export default function OutlineTool() {
  const active = useFocusedTab()

  return (
    <ScrollArea className="h-full">
      <div className="pb-2">
        {active?.desc.kind === "network" ? (
          <NetworkOutline networkId={active.desc.networkId} />
        ) : active?.desc.kind === "run" ? (
          <RunOutline runId={active.desc.runId} />
        ) : (
          // The outline stays selectable with no network open, like VS Code's, so
          // this empty state is the normal view on a list tab.
          <div className="flex flex-col gap-3 px-5 py-2 text-[13px] text-muted-foreground">
            <p>Nothing to outline. Open a network or a run.</p>
            <button
              onClick={() => revealTool("networks")}
              className="rounded-sm bg-primary px-2 py-1 text-primary-foreground hover:opacity-90"
            >
              Show networks
            </button>
          </div>
        )}
      </div>
    </ScrollArea>
  )
}
