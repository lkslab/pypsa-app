/** A `/`-triggered composer command. Only `study` exists this phase; the list
 * is the discovery surface future skills slot into. */
export interface SlashCommand {
  /** Matched against the composer text as `/{command}`. */
  command: string
  label: string
  description: string
}

export const SLASH_COMMANDS: SlashCommand[] = [
  {
    command: "study",
    label: "/study",
    description: "Turn this session into a guided PyPSA-Eur study",
  },
]

/**
 * Slash commands matching the composer text, or `null` when the text does not
 * start with `/` (no menu at all). An empty (but non-null) array means the
 * typed text matched no command, so the caller still renders no menu.
 */
export function matchSlashCommands(value: string): SlashCommand[] | null {
  if (!value.startsWith("/")) return null
  const query = value.slice(1).toLowerCase()
  return SLASH_COMMANDS.filter((c) => c.command.startsWith(query))
}
