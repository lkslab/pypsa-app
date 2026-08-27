import { useEffect } from "react"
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
import { NETWORK_NAME_LOOKUP, useNetworks, useProjects, useRuns } from "@/lib/api/queries"
import { isMac } from "@/lib/keys"
import { usePaletteStore } from "@/stores/palette"
import { useFocusedNetworkId } from "@/stores/tabs"
import { groupedCommands, networkCommands, projectCommands, runCommands, type CommandCtx } from "./commands"

function isTypingTarget(target: EventTarget | null) {
  const el = target as HTMLElement | null
  return !!el && (el.isContentEditable || el.tagName === "INPUT" || el.tagName === "TEXTAREA")
}

function PaletteBody({ onDone }: { onDone: () => void }) {
  const networkId = useFocusedNetworkId()
  const navigate = useNavigate()
  const inWorkspace = useLocation().pathname.startsWith("/projects/")
  const { runsEnabled, canAdminister, readOnly } = useAuth()
  const { data } = useNetworks(NETWORK_NAME_LOOKUP)
  // Same params as the runs list page, so this shares that query rather than adding one.
  const { data: runs } = useRuns({ limit: 50, sort_by: "created_at", sort_dir: "desc" }, runsEnabled)
  // Same params as the sidebar and the project facet, so this shares their cache entry.
  const { data: projects } = useProjects()

  const ctx: CommandCtx = { networkId, runsEnabled, canAdminister, readOnly, inWorkspace, navigate }

  // Not memoized: Editor predicates read live store state, so a cached list would
  // show stale enabled-ness. Building ~150 command objects per render is cheap.
  const groups = groupedCommands(ctx, [
    ...networkCommands(data?.data ?? []),
    ...runCommands(runs?.data ?? []),
    ...projectCommands(projects?.data ?? []),
  ])

  return (
    <>
      <CommandInput placeholder="Type a command or search…" />
      <CommandList>
        <CommandEmpty>No results found.</CommandEmpty>
        {groups.map(([group, cmds]) => (
          <CommandGroup key={group} heading={group}>
            {cmds.map((cmd) => (
              <CommandItem
                key={cmd.id}
                value={cmd.label}
                keywords={[group]}
                onSelect={() => {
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
    </>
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
      <Command>
        <PaletteBody onDone={() => setOpen(false)} />
      </Command>
    </CommandDialog>
  )
}
