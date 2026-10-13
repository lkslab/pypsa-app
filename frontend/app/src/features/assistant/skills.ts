/**
 * The skills a user can invoke directly: the UI copy per skill, and the
 * leading `/<skill>` command parser the composer shares with its menu.
 */
import type { SkillName } from "@/lib/api/client"

/** Keyed by the API's `SkillName`, so a new backend skill fails `tsc` until it is labelled here. */
export const SKILLS: Record<SkillName, { label: string; description: string }> = {
  study: {
    label: "Study",
    description: "Interview method for scoping your energy question into a runnable study",
  },
}

export const SKILL_NAMES = Object.keys(SKILLS) as SkillName[]

export function isSkillName(name: string): name is SkillName {
  return Object.hasOwn(SKILLS, name)
}

/**
 * A leading `/<known skill>` followed by whitespace or the end of the text.
 * `rest` is what follows, with the separating whitespace dropped. Anything
 * else (an unknown name, a mid-text slash, `/studyx`) is plain text, null.
 */
export function parseSkillCommand(text: string): { skill: SkillName; rest: string } | null {
  const match = /^\/(\S+)(?:\s+([\s\S]*))?$/.exec(text)
  if (!match || !isSkillName(match[1])) return null
  return { skill: match[1], rest: match[2] ?? "" }
}
