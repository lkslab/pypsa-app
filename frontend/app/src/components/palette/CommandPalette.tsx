import { useEffect, useState } from "react"
import { useLocation, useNavigate } from "react-router"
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
import { NETWORK_NAME_LOOKUP, useNetworks, useProjectContents, useProjects, useRuns } from "@/lib/api/queries"
import { isMac } from "@/lib/keys"
import { canEdit } from "@/lib/roles"
import { usePaletteStore } from "@/stores/palette"
import { useFocusedNetworkId, useTabStore } from "@/stores/tabs"
import {
  groupedCommands,
  networkCommands,
  projectCommands,
  runCommands,
  sessionCommands,
  type CommandCtx,
} from "./commands"
import { searchCommandGroups } from "./search"

function isTypingTarget(target: EventTarget | null) {
  const el = target as HTMLElement | null
  return !!el && (el.isContentEditable || el.tagName === "INPUT" || el.tagName === "TEXTAREA")
}

function PaletteBody({ onDone }: { onDone: () => void }) {
  const networkId = useFocusedNetworkId()
  const navigate = useNavigate()
  const pathname = useLocation().pathname
  const inWorkspace = pathname.startsWith("/projects/")
  const { runsEnabled, canAdminister, deploymentMode } = useAuth()
  const { data } = useNetworks(NETWORK_NAME_LOOKUP)
  // Same params as the runs list page, so this shares that query rather than adding one.
  const { data: runs } = useRuns({ limit: 50, sort_by: "created_at", sort_dir: "desc" }, runsEnabled)
  // Same params as the sidebar and the project facet, so this shares their cache entry.
  const { data: projects } = useProjects()
  const activeProjectId = useTabStore((s) => s.activeProjectId)
  const activeProjectRole = projects?.data?.find((p) => p.id === activeProjectId)?.effective_role
  // Same params as the sidebar, so this shares its cache entry rather than adding one.
  const { data: contents } = useProjectContents(activeProjectId || undefined)
  const [query, setQuery] = useState("")

  const ctx: CommandCtx = {
    networkId,
    runsEnabled,
    canAdminister,
    inWorkspace,
    isLocal: deploymentMode === "local",
    canEditActiveProject: activeProjectRole !== undefined && canEdit(activeProjectRole),
    navigate,
    pathname,
  }

  // Not memoized: Editor predicates read live store state, so a cached list would
  // show stale enabled-ness. Building ~150 command objects per render is cheap.
  const groups = searchCommandGroups(
    groupedCommands(ctx, [
      ...networkCommands(data?.data ?? []),
      ...runCommands(runs?.data ?? []),
      ...projectCommands(projects?.data ?? []),
      ...(activeProjectId ? sessionCommands(contents?.sessions ?? [], activeProjectId) : []),
    ]),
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

export function CommandPalette() {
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
      <PaletteBody onDone={() => setOpen(false)} />
    </CommandDialog>
  )
}
