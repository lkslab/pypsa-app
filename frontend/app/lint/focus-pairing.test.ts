import { describe, it } from "vitest"
import { RuleTester } from "oxlint/plugins-dev"
import { focusPairing } from "./focus-pairing.ts"

RuleTester.describe = describe
RuleTester.it = it

const tester = new RuleTester({
  languageOptions: { parserOptions: { lang: "tsx" } },
})

const message = (cls: string) =>
  `"${cls}" needs a focus-visible ring width (ring-<n>) or outline style (outline-solid) on the same element (focus-pairing): DESIGN.md §8, the focus indicator is never removed without a replacement`

tester.run("design/focus-pairing", focusPairing, {
  valid: [
    `const a = <div className="outline-none focus-visible:ring-2" />`,
    `const a = <div className="outline-hidden focus-visible:outline-solid focus-visible:outline-2" />`,
    `const a = <div className="outline-none focus-visible:ring" />`,
    `const a = <div className="outline-none focus-visible:ring-[3px]" />`,
    `const a = <div className="focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring" />`,
    `const a = <div className="flex gap-2 outline-ring" />`,
    "const re = /outline-none/",
  ],
  invalid: [
    {
      code: `const a = <div className="flex outline-none" />`,
      errors: [{ message: message("outline-none"), line: 1, column: 31 }],
    },
    {
      code: `const a = <div className="outline-hidden" />`,
      errors: [{ message: message("outline-hidden") }],
    },
    {
      code: `const a = <div className="focus-visible:outline-none" />`,
      errors: [{ message: message("focus-visible:outline-none") }],
    },
    {
      code: `const a = <div className="outline-none focus-visible:ring-0" />`,
      errors: [{ message: message("outline-none") }],
    },
    {
      code: `const a = <div className="outline-none has-focus-visible:ring-2" />`,
      errors: [{ message: message("outline-none") }],
    },
    {
      code: `const a = <div className="outline-none focus-visible:ring-inset" />`,
      errors: [{ message: message("outline-none") }],
    },
    {
      code: `const a = <div className="outline-none focus-visible:ring-offset-2" />`,
      errors: [{ message: message("outline-none") }],
    },
    {
      code: `const a = <div className="outline-none focus-visible:ring-ring" />`,
      errors: [{ message: message("outline-none") }],
    },
    {
      code: `const a = <div className="outline-none focus-visible:outline-2" />`,
      errors: [{ message: message("outline-none") }],
    },
    {
      code: `const a = <div className="outline-none focus-visible:outline-offset-2" />`,
      errors: [{ message: message("outline-none") }],
    },
    {
      code: `const a = <div className="outline-none focus-visible:outline-ring" />`,
      errors: [{ message: message("outline-none") }],
    },
    {
      code: "const a = `flex ${x} outline-none`",
      errors: [{ message: message("outline-none") }],
    },
  ],
})
