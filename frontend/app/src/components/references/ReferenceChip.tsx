import type { MouseEvent } from "react"
import { Unlink } from "lucide-react"
import { useNavigate } from "react-router"
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@/components/ui/hover-card"
import { projectPath, useOpenInProject } from "@/lib/open"
import { useTabStore } from "@/stores/tabs"
import { NotFoundCard } from "./cards"
import { KINDS, type RefKind, type RefKindSpec } from "./kinds"

const CHIP_CLASS =
  "inline-flex items-center gap-1 rounded-sm bg-muted px-1 font-medium whitespace-nowrap hover:bg-accent"

/**
 * An inline `:run{id="…"}` / `:network{…}` / `:report{…}` reference, resolved
 * against the active project. A link with a hover card once resolved, a
 * not-found span once resolution fails, or a pending placeholder while the
 * query runs, never a bare id, since that would send the reader nowhere.
 *
 * `kind` picks the spec out of `KINDS` and hands it to `ReferenceChipFor`,
 * generic over the entity type. Indexing `KINDS` by the union `RefKind`
 * itself would collapse each spec's methods to an unusable intersection.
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
  const navigate = useNavigate()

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
  const Card = spec.Card
  const target = spec.target
  const href = target.kind === "tab" ? projectPath(pid, target.descriptor(id)) : target.path(pid, id)
  const onOpen = () => {
    if (target.kind === "tab") openInProject(target.descriptor(id))
    else navigate(href)
  }

  return (
    <HoverCard>
      <HoverCardTrigger
        render={
          <a
            href={href}
            onClick={(event: MouseEvent) => {
              event.preventDefault()
              onOpen()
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
