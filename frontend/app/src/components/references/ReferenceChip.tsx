import type { MouseEvent } from "react"
import { Unlink } from "lucide-react"
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@/components/ui/hover-card"
import { projectPath, useOpenInProject } from "@/lib/open"
import { useTabStore } from "@/stores/tabs"
import { NotFoundCard } from "./cards"
import { KINDS, type RefKind, type RefKindSpec } from "./kinds"

const CHIP_CLASS =
  "inline-flex items-center gap-1 rounded-sm bg-muted px-1 font-medium whitespace-nowrap hover:bg-accent"

/**
 * An inline `:run{id="…"}` / `:network{…}` / `:report{…}` reference, resolved
 * against the active project. Pending while its query is in flight, a link
 * with a hover card once resolved, or a plain not-found span - never a bare
 * id, since that would send the reader nowhere.
 *
 * `kind` picks the spec out of `KINDS` and hands it to `ReferenceChipFor`,
 * which is generic over the entity type - indexing `KINDS` by the union
 * `RefKind` itself would collapse each spec's methods to an unusable
 * intersection, so the entity type is pinned per call instead.
 */
export function ReferenceChip({ kind, id }: { kind: RefKind; id: string }) {
  if (kind === "run") return <ReferenceChipFor spec={KINDS.run} id={id} />
  if (kind === "network") return <ReferenceChipFor spec={KINDS.network} id={id} />
  return <ReferenceChipFor spec={KINDS.report} id={id} />
}

function ReferenceChipFor<T>({ spec, id }: { spec: RefKindSpec<T>; id: string }) {
  const query = spec.useEntity(id)
  const activeProjectId = useTabStore((s) => s.activeProjectId)
  const entity = query.data
  const openInProject = useOpenInProject(entity ? spec.projectId(entity) : undefined)

  if (query.isPending) {
    return (
      <span className={CHIP_CLASS}>
        {spec.Icon(undefined)}
        {id.slice(0, 8)}
      </span>
    )
  }

  const resolved = entity !== undefined && spec.projectId(entity) === activeProjectId

  if (!resolved) {
    return (
      <HoverCard>
        <HoverCardTrigger
          render={
            <span className="inline-flex items-center gap-1 whitespace-nowrap text-muted-foreground">
              <Unlink className="size-3.5" />
              {`${spec.noun} ${id.slice(0, 8)} not found`}
            </span>
          }
        />
        <HoverCardContent>
          <NotFoundCard noun={spec.noun} id={id} />
        </HoverCardContent>
      </HoverCard>
    )
  }

  const pid = spec.projectId(entity)
  const desc = spec.descriptor(id)
  const Card = spec.Card

  return (
    <HoverCard>
      <HoverCardTrigger
        render={
          <a
            href={projectPath(pid, desc)}
            onClick={(event: MouseEvent) => {
              event.preventDefault()
              openInProject(desc)
            }}
            className={CHIP_CLASS}
          >
            {spec.Icon(entity)}
            {spec.label(entity)}
          </a>
        }
      />
      <HoverCardContent>
        <Card entity={entity} />
      </HoverCardContent>
    </HoverCard>
  )
}
