import { describe, it } from "vitest"
import { RuleTester } from "oxlint/plugins-dev"
import { ctaCopy } from "./cta-copy.ts"

RuleTester.describe = describe
RuleTester.it = it

const tester = new RuleTester({
  languageOptions: { parserOptions: { lang: "tsx" } },
})

const message = (text: string) =>
  `"${text}" is CTA copy: DESIGN.md §6 wants verb + noun, never "New X" or bare "OK"`

tester.run("design/cta-copy", ctaCopy, {
  valid: [
    `const a = <button>Add to map</button>`,
    `const a = { unseenLabel: "New results" }`,
    "const a = <Field label={`New ${x}`} />",
    `const a = <button>Create project</button>`,
    `const a = <Field label="Create project" />`,
    `const a = { title: "New report" }`,
    {
      code: `const a = <Field label="New password" />`,
      options: [{ allow: ["New password"] }],
    },
  ],
  invalid: [
    {
      code: `const a = <button>New project</button>`,
      errors: [{ message: message("New project") }],
    },
    {
      code: `const a = <Field label="New chat" />`,
      errors: [{ message: message("New chat") }],
    },
    {
      code: `const a = <Field label={"New chat"} />`,
      errors: [{ message: message("New chat") }],
    },
    {
      code: `const a = <button aria-label="New report" />`,
      errors: [{ message: message("New report") }],
    },
    {
      code: `const a = { label: "New report" }`,
      errors: [{ message: message("New report") }],
    },
    {
      code: `const a = <button>OK</button>`,
      errors: [{ message: message("OK") }],
    },
    {
      code: `const ok = "OK"`,
      errors: [{ message: message("OK") }],
    },
    {
      code: `const a = <Field label="New password" />`,
      options: [{ allow: ["New project"] }],
      errors: [{ message: message("New password") }],
    },
  ],
})
