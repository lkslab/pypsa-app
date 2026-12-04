import { describe, it } from "vitest"
import { RuleTester } from "oxlint/plugins-dev"
import { BANS, bannedClasses, type BanName } from "./banned-classes.ts"

RuleTester.describe = describe
RuleTester.it = it

const tester = new RuleTester({
  languageOptions: { parserOptions: { lang: "tsx" } },
})

const SAMPLES: Record<BanName, [hit: string, nearMiss: string]> = {
  uppercase: ["uppercase", "toUpperCase"],
  shadow: ["shadow-lg", "shadow-sm"],
  "font-bold": ["font-bold", "font-semibold"],
  "text-size": ["text-lg", "text-sm"],
  "text-display": ["text-4xl", "text-2xl"],
  "rounded-size": ["rounded-2xl", "rounded-md"],
  "rounded-bare": ["rounded", "rounded-t-xl"],
  breakpoint: ["xl:flex", "md:flex"],
  "z-index": ["z-10", "z-raised"],
}

const perBan = Object.entries(SAMPLES) as [BanName, [string, string]][]

tester.run("design/banned-classes", bannedClasses, {
  valid: [
    `const a = <div className="flex gap-2 text-sm rounded-md" />`,
    ...perBan.map(([, [, nearMiss]]) => `const a = <div className="${nearMiss}" />`),
    "const re = /uppercase font-bold/",
    `const a = <div className="z-raised z-sticky z-pinned z-overlay" />`,
    {
      code: `const a = <div className="font-bold text-sm" />`,
      options: [{ allow: ["font-bold"] }],
    },
  ],
  invalid: [
    {
      code: `const a = <div className="uppercase font-bold" />`,
      errors: [
        {
          message: '"uppercase" is banned (uppercase): sentence case everywhere, no ALL CAPS',
          line: 1,
          column: 26,
        },
        {
          message:
            '"font-bold" is banned (font-bold): titles use font-semibold, font-bold is for the auth pages',
          line: 1,
          column: 36,
        },
      ],
    },
    ...perBan.map(([name, [hit]]) => ({
      code: `const a = <div className="flex ${hit} gap-2" />`,
      errors: [
        {
          message: `"${hit.match(BANS[name].pattern)![0]}" is banned (${name}): ${BANS[name].reason}`,
        },
      ],
    })),
    {
      code: `const a = <div className="flex xl:flex-col gap-2" />`,
      errors: [{ message: `"xl:flex-col" is banned (breakpoint): ${BANS.breakpoint.reason}` }],
    },
    {
      code: `const a = <div className="relative -z-10" />`,
      errors: [{ message: `"-z-10" is banned (z-index): ${BANS["z-index"].reason}` }],
    },
    {
      code: `const a = <div className="relative z-[999]" />`,
      errors: [{ message: `"z-[999]" is banned (z-index): ${BANS["z-index"].reason}` }],
    },
    {
      code: "const a = `flex ${x} uppercase`",
      errors: [{ message: `"uppercase" is banned (uppercase): ${BANS.uppercase.reason}` }],
    },
    {
      code: `const a = <div className="font-bold uppercase" />`,
      options: [{ allow: ["font-bold"] }],
      errors: [{ message: `"uppercase" is banned (uppercase): ${BANS.uppercase.reason}` }],
    },
    {
      code: 'const a = "a\\nrounded"',
      errors: [
        {
          message: `"rounded" is banned (rounded-bare): ${BANS["rounded-bare"].reason}`,
          column: 14,
        },
      ],
    },
    {
      code: 'const a = "xl:fle\\x78"',
      errors: [
        {
          message: `"xl:flex" is banned (breakpoint): ${BANS.breakpoint.reason}`,
          column: 10,
          endColumn: 22,
        },
      ],
    },
  ],
})
