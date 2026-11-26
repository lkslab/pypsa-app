import path from "node:path"
import { defineConfig } from "vitest/config"
import react from "@vitejs/plugin-react"
import tailwindcss from "@tailwindcss/vite"

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
  server: {
    proxy: {
      "/api": {
        target: "http://127.0.0.1:4318",
        changeOrigin: true,
      },
      "/v1": {
        target: "http://127.0.0.1:4318",
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: "../testbench/static",
    emptyOutDir: true,
  },
  test: {
    // Components need a document; the pure modules do not care which
    // environment they get.
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
    restoreMocks: true,
  },
})
