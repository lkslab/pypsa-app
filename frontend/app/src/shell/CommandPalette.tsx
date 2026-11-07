import { useQueryClient } from "@tanstack/react-query"
import { useEffect, useMemo, useState } from "react"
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
import { QueryBoundary } from "@/components/QueryBoundary"
import { Kbd } from "@/components/ui/kbd"
import { useSidebar } from "@/components/ui/sidebar"
import { useActiveSessions } from "@/features/assistant"
import { useAuth } from "@/stores/auth"
import { useShellStore } from "./store"
import { useProjectContents, useProjects } from "@/lib/api/queries"
import { isMac, isTypingTarget } from "@/lib/keys"
import { canEdit } from "@/lib/roles"
import { useFocusedDescriptor, useProjectId, useTabStore } from "@/workspace"
import {
  entityCommands,
  groupedCommands,
  projectCommands,
  sessionCommands,
  type CommandCtx,
} from "./commands"
import { EXPLORER_KINDS } from "./explorer-model"
import { searchCommandGroups } from "./search"

function PaletteBody({ onDone }: { onDone: () => void }) {
  const { toggleSidebar } = useSidebar()
  const selectSession = useActiveSessions((s) => s.setActiveSession)
  const focused = useFocusedDescriptor()
  const networkPath = focused?.kind === "network" ? focused.path : undefined
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { runsEnabled, canAdminister, deploymentMode } = useAuth()
  // Same params as the sidebar and the project facet, so this shares their cache entry.
  const { data: projects } = useProjects()
  const activeProjectId = useProjectId()
  const inWorkspace = activeProjectId !== undefined
  const activeProjectRole = projects?.data?.find((p) => p.id === activeProjectId)?.effective_role
  // Same params as the sidebar, so this shares its cache entry rather than adding one.
  const { data: contents } = useProjectContents(activeProjectId || undefined)
  // A fixed loop over a static table, so the hooks run in the same order every render.
  // The kinds share the sidebar's queries, and a kind that is off lists nothing.
  const lists = EXPLORER_KINDS.map((kind) => kind.explorer!.useList(activeProjectId || undefined))
  // Editor predicates read live tab-store state, so it is a memo input.
  const tabState = useTabStore()
  const [query, setQuery] = useState("")

  const isLocal = deploymentMode === "local"
  const canEditActiveProject = activeProjectRole !== undefined && canEdit(activeProjectRole)
  const ctx: CommandCtx = useMemo(
    () => ({
      networkPath,
      runsEnabled,
      canAdminister,
      inWorkspace,
      isLocal,
      canEditActiveProject,
      navigate,
      toggleSidebar,
      selectSession,
      queryClient,
    }),
    [
      networkPath,
      runsEnabled,
      canAdminister,
      inWorkspace,
      isLocal,
      canEditActiveProject,
      navigate,
      toggleSidebar,
      selectSession,
      queryClient,
    ],
  )

  const kindItems = lists.map((l) => (l.unavailable ? undefined : l.items))
  const all = useMemo(
    () =>
      groupedCommands(
        ctx,
        activeProjectId
          ? [
              ...EXPLORER_KINDS.flatMap((kind, i) =>
                kindItems[i] ? entityCommands(kind, kindItems[i], activeProjectId) : [],
              ),
              ...sessionCommands(contents?.sessions ?? [], activeProjectId),
            ]
          : projectCommands(projects?.data ?? []),
      ),
    // `kindItems` is rebuilt each render; its contents change only with the queries.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [ctx, ...kindItems, contents?.sessions, projects, activeProjectId, tabState],
  )
  const groups = searchCommandGroups(all, query)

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

export function CommandPalette() {
  const open = useShellStore((s) => s.paletteOpen)
  const setOpen = useShellStore((s) => s.setPaletteOpen)

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key.toLowerCase() !== "k" || !(isMac ? e.metaKey : e.ctrlKey) || e.altKey || e.shiftKey)
        return
      const s = useShellStore.getState()
      if (!s.paletteOpen && isTypingTarget(e.target)) return
      e.preventDefault()
      s.setPaletteOpen(!s.paletteOpen)
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [])

  return (
    <CommandDialog open={open} onOpenChange={setOpen}>
      <QueryBoundary>
        <PaletteBody onDone={() => setOpen(false)} />
      </QueryBoundary>
    </CommandDialog>
  )
}
