import { useEffect, useState } from "react"
import { useNavigate } from "react-router"
import {
  Command,
  CommandDialog,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command"
import { Kbd } from "@/components/ui/kbd"
import { useAuth } from "@/stores/auth"
import { useProjectContents, useProjectNetworks, useProjectRuns, useProjects } from "@/lib/api/queries"
import { isMac, isTypingTarget } from "@/lib/keys"
import { canEdit } from "@/lib/roles"
import { usePaletteStore } from "@/stores/palette"
import { useFocusedDescriptor, useProjectId } from "@/workspace"
import {
  groupedCommands,
  networkCommands,
  projectCommands,
  reportCommands,
  runCommands,
  sessionCommands,
  type CommandCtx,
} from "./commands"
import { searchCommandGroups } from "./search"

/** What only the shell can do, passed in because the palette cannot import it. */
export interface PaletteHost {
  toggleSidebar: () => void
  selectSession: (projectId: string, sessionId: string) => void
}

function PaletteBody({ onDone, host }: { onDone: () => void; host: PaletteHost }) {
  const focused = useFocusedDescriptor()
  const networkPath = focused?.kind === "network" ? focused.path : undefined
  const navigate = useNavigate()
  const { runsEnabled, canAdminister, deploymentMode } = useAuth()
  // Same params as the sidebar and the project facet, so this shares their cache entry.
  const { data: projects } = useProjects()
  const activeProjectId = useProjectId()
  const inWorkspace = activeProjectId !== undefined
  const activeProjectRole = projects?.data?.find((p) => p.id === activeProjectId)?.effective_role
  // Same params as the sidebar, so this shares its cache entry rather than adding one.
  const { data: contents } = useProjectContents(activeProjectId || undefined)
  const { data: networks } = useProjectNetworks(activeProjectId || undefined)
  // Same params as the sidebar, so this shares its cache entry and every run it lists.
  const { data: runs } = useProjectRuns(activeProjectId || undefined, runsEnabled)
  const [query, setQuery] = useState("")

  const ctx: CommandCtx = {
    networkPath,
    runsEnabled,
    canAdminister,
    inWorkspace,
    isLocal: deploymentMode === "local",
    canEditActiveProject: activeProjectRole !== undefined && canEdit(activeProjectRole),
    navigate,
    ...host,
  }

  // Not memoized: Editor predicates read live store state, so a cached list would
  // show stale enabled-ness. Building ~150 command objects per render is cheap.
  const groups = searchCommandGroups(
    groupedCommands(
      ctx,
      activeProjectId
        ? [
            ...networkCommands(networks?.data ?? [], activeProjectId),
            ...reportCommands(contents?.reports ?? [], activeProjectId),
            ...runCommands(runs?.data ?? [], activeProjectId),
            ...sessionCommands(contents?.sessions ?? [], activeProjectId),
          ]
        : projectCommands(projects?.data ?? []),
    ),
    query,
  )

  return (
    <Command items={groups} value={query} onValueChange={setQuery}>
      <CommandInput placeholder="Type a command or search…" />
      <CommandList>
        <CommandEmpty>No results found.</CommandEmpty>
        {groups.map((group) => (
          <CommandGroup key={group.value} heading={group.value} items={group.items}>
            {group.items.map((cmd) => (
              <CommandItem
                key={cmd.id}
                value={cmd}
                onClick={() => {
                  onDone()
                  cmd.run(ctx)
                }}
              >
                {cmd.icon && <cmd.icon />}
                <span>{cmd.label}</span>
                {cmd.shortcut && <Kbd className="ml-auto">{cmd.shortcut}</Kbd>}
              </CommandItem>
            ))}
          </CommandGroup>
        ))}
      </CommandList>
    </Command>
  )
}

export function CommandPalette({ host }: { host: PaletteHost }) {
  const { open, setOpen } = usePaletteStore()

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key.toLowerCase() !== "k" || !(isMac ? e.metaKey : e.ctrlKey) || e.altKey || e.shiftKey) return
      const s = usePaletteStore.getState()
      if (!s.open && isTypingTarget(e.target)) return
      e.preventDefault()
      s.setOpen(!s.open)
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [])

  return (
    <CommandDialog open={open} onOpenChange={setOpen}>
      <PaletteBody onDone={() => setOpen(false)} host={host} />
    </CommandDialog>
  )
}
