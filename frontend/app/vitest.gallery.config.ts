import path from "node:path"
import { defineConfig } from "vitest/config"

// The chart gallery is a render job that runs under vitest only for its TypeScript and `@/` alias handling.
export default defineConfig({
  resolve: {
    alias: { "@": path.resolve(import.meta.dirname, "./src") },
  },
  test: {
    environment: "node",
    include: ["src/features/charts/gallery/render.ts"],
    testTimeout: 120_000,
  },
})
