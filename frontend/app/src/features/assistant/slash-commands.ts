/**
 * The `/`-triggered composer commands, one per skill move the agent's
 * transition table knows (`src/agent/skills.py`): `/study` and `/playground`
 * enter a skill, `/analyse` leaves the playground for the main mode. Which
 * of them a session may take right now comes from the server as
 * `skill_options`; the menu shows the rest disabled rather than hiding them,
 * so the current mode reads as active.
 */
export interface SlashCommand {
  /** Matched against the composer text as `/{command}`. */
  command: string
  label: string
  description: string
  /** The skill the command moves the session to, null for the main mode. */
  target: string | null
}

export const SLASH_COMMANDS: SlashCommand[] = [
  {
    command: "study",
    label: "/study",
    description: "Turn this session into a guided PyPSA-Eur study",
    target: "study",
  },
  {
    command: "playground",
    label: "/playground",
    description: "Explain concepts on small runnable PyPSA toy models",
    target: "playground",
  },
  {
    command: "analyse",
    label: "/analyse",
    description: "Leave the playground and work on the project's own networks",
    target: null,
  },
]

/**
 * Slash commands matching the composer text, or `null` when the text does not
 * start with `/` (no menu at all). An empty (but non-null) array means the
 * typed text matched no command, so the caller still renders no menu. With
 * `visible` (the session's `skill_options` plus its active skill) only the
 * commands whose target is among them are listed.
 */
export function matchSlashCommands(
  value: string,
  visible?: readonly (string | null)[],
): SlashCommand[] | null {
  if (!value.startsWith("/")) return null
  const query = value.slice(1).toLowerCase()
  return SLASH_COMMANDS.filter(
    (c) => c.command.startsWith(query) && (visible === undefined || visible.includes(c.target)),
  )
}
