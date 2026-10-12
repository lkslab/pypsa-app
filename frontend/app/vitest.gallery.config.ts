import path from "node:path"
import { defineConfig } from "vitest/config"

// The chart gallery is a render job, not a test suite: it runs under vitest only
// to borrow its TypeScript and `@/` alias handling. The default config never
// collects gallery.render.ts (its name does not match the test pattern).
export default defineConfig({
  resolve: {
    alias: { "@": path.resolve(import.meta.dirname, "./src") },
  },
  test: {
    environment: "node",
    include: ["src/components/chart/gallery.render.ts"],
    testTimeout: 120_000,
  },
})
