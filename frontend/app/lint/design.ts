import { bannedClasses } from "./banned-classes.ts"
import { ctaCopy } from "./cta-copy.ts"

export default {
  meta: { name: "design" },
  rules: { "banned-classes": bannedClasses, "cta-copy": ctaCopy },
}
