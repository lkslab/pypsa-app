/** The skills a user can invoke directly, with the `/<skill>` parser the composer and its menu share. */
import type { SkillName } from "@/lib/api/client"

/** Keyed by the API's `SkillName`, so a new backend skill fails `tsc` until it is labelled here. */
export const SKILLS: Record<SkillName, { label: string; description: string }> = {
  study: {
    label: "Study",
    description: "Interview method for scoping your energy question into a runnable study",
  },
  playground: {
    label: "Playground",
    description: "Explain a concept or try a small what-if on the knowledge base's toy models",
  },
}

export const SKILL_NAMES = Object.keys(SKILLS) as SkillName[]

export function isSkillName(name: string): name is SkillName {
  return Object.hasOwn(SKILLS, name)
}

/**
 * A leading `/<known skill>` then whitespace or the end of the text, else null.
 * `rest` is the text after it.
 */
export function parseSkillCommand(text: string): { skill: SkillName; rest: string } | null {
  const match = /^\/(\S+)(?:\s+([\s\S]*))?$/.exec(text)
  const name = match?.[1].toLowerCase()
  if (!match || !name || !isSkillName(name)) return null
  return { skill: name, rest: match[2] ?? "" }
}
