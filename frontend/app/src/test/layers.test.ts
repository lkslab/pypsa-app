import { readdirSync, readFileSync } from "node:fs";
import { dirname, join, relative, sep } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const SRC = join(dirname(fileURLToPath(import.meta.url)), "..");

function under(path: string, prefix: string): boolean {
  return path === prefix || path.startsWith(`${prefix}/`);
}

/** Layer of a path under `src/` (no extension needed), or null if unclassified. */
export function layerOf(path: string): number | null {
  const p = path.replace(/\.(tsx?|css)$/, "");
  if (p === "App" || p === "main") return 7;
  if (under(p, "components/shell")) return 6;
  if (under(p, "features")) return 5;
  if (under(p, "components/references") || under(p, "components/palette"))
    return 4;
  if (under(p, "workspace")) return 3;
  if (under(p, "stores")) return 2;
  if (
    under(p, "components/ui") ||
    under(p, "components/data-table") ||
    under(p, "components/chart") ||
    /^components\/[^/]+$/.test(p)
  )
    return 1;
  if (under(p, "lib") || under(p, "hooks")) return 0;
  return null;
}

interface Edge {
  from: string;
  to: string;
  line: number;
  typeOnly: boolean;
}

function walk(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const full = join(dir, e.name);
    return e.isDirectory() ? walk(full) : [full];
  });
}

function isTypeOnly(clause: string): boolean {
  const c = clause.trim();
  if (c.startsWith("type ") || c.startsWith("type{")) return true;
  const m = /^\{([^}]*)\}$/.exec(c);
  if (!m) return false;
  const specs = m[1]
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  return specs.length > 0 && specs.every((s) => s.startsWith("type "));
}

const STATIC =
  /\b(?:import|export)\b((?:(?!\b(?:import|export)\b)[^;'"])*?)\bfrom\s*["'](@\/[^"']+)["']/g;
const BARE = /\bimport\s*["'](@\/[^"']+)["']/g;
const DYNAMIC = /\bimport\(\s*["'](@\/[^"']+)["']\s*\)/g;

function lineAt(text: string, index: number): number {
  return text.slice(0, index).split("\n").length;
}

export function parseEdges(rel: string, text: string): Edge[] {
  const edges: Edge[] = [];
  for (const m of text.matchAll(STATIC)) {
    edges.push({
      from: rel,
      to: m[2].slice(2),
      line: lineAt(text, m.index),
      typeOnly: isTypeOnly(m[1]),
    });
  }
  for (const re of [BARE, DYNAMIC]) {
    for (const m of text.matchAll(re)) {
      edges.push({
        from: rel,
        to: m[1].slice(2),
        line: lineAt(text, m.index),
        typeOnly: false,
      });
    }
  }
  return edges;
}

const sources = walk(SRC)
  .map((file) => relative(SRC, file).split(sep).join("/"))
  .filter(
    (rel) =>
      /\.tsx?$/.test(rel) &&
      !/\.test\.[^/]+$/.test(rel) &&
      !rel.endsWith(".d.ts") &&
      !rel.startsWith("test/"),
  );

function collectEdges(): Edge[] {
  return sources.flatMap((rel) =>
    parseEdges(rel, readFileSync(join(SRC, rel), "utf8")),
  );
}

const noExt = (p: string) => p.replace(/\.(tsx?|css)$/, "");

interface DebtLine {
  from: string;
  to: string;
  unit: string;
}

/** Lower-to-higher edges that stay, each with its unit. `from` and `to` are path prefixes. */
const DEBT: DebtLine[] = [
  { from: "lib/registry/carriers", to: "stores/theme", unit: "#304" },
  { from: "components/ui/sonner", to: "stores/theme", unit: "#304" },
  {
    from: "lib/api/queries/reports",
    to: "stores/report-drafts",
    unit: "#307",
  },
  { from: "lib/open", to: "workspace", unit: "#453" },
  { from: "lib/api/queries", to: "workspace", unit: "#453" },
  { from: "stores/workspace-layout", to: "workspace", unit: "#453" },
];

const STORES_ALLOWED = [
  "auth",
  "auth-provider",
  "theme",
  "dialogs",
  "palette",
  "breadcrumb",
  "file-chooser",
];
const STORES_DEBT: Record<string, string> = {
  "chat-drafts": "#306",
  "first-chat-handoff": "#306",
  "report-drafts": "#307",
  "workspace-layout": "#453",
  "mobile-view": "#453",
};

function debtLine(e: Edge): DebtLine | undefined {
  const from = noExt(e.from);
  const to = noExt(e.to);
  return DEBT.find((d) => under(from, d.from) && under(to, d.to));
}

const isRegistryEdge = (e: Edge) =>
  e.from === "workspace/kinds.ts" &&
  /^features\/[^/]+\/kind$/.test(noExt(e.to));

const edges = collectEdges();
const valueEdges = edges.filter((e) => !e.typeOnly);

describe("layerOf", () => {
  it.each([
    ["lib/api/client.ts", 0],
    ["hooks/use-x.ts", 0],
    ["components/ui/button.tsx", 1],
    ["components/NotFound", 1],
    ["components/data-table/x.tsx", 1],
    ["components/chart/x.tsx", 1],
    ["stores/theme", 2],
    ["workspace", 3],
    ["components/references/X.tsx", 4],
    ["components/palette/X.tsx", 4],
    ["components/palette-swatch.tsx", 1],
    ["components/palette/x.tsx", 4],
    ["features/networks", 5],
    ["components/shell/Sidebar.tsx", 6],
    ["App.tsx", 7],
    ["main.tsx", 7],
    ["test/setup.ts", null],
    ["index.css", null],
  ])("%s -> %s", (path, layer) => {
    expect(layerOf(path)).toBe(layer);
  });
});

describe("parseEdges", () => {
  it("keeps a value re-export after an export type line", () => {
    const e = parseEdges(
      "lib/a.ts",
      'export type Id = number\nexport { b } from "@/stores/x"\n',
    );
    expect(e.map((x) => x.typeOnly)).toEqual([false]);
  });

  it("keeps a value import after a comment mentioning import type", () => {
    const e = parseEdges(
      "lib/a.ts",
      '// import type helpers\nimport { b } from "@/stores/x"\n',
    );
    expect(e.map((x) => x.typeOnly)).toEqual([false]);
  });

  it("marks import type as type-only", () => {
    const e = parseEdges("lib/a.ts", 'import type { B } from "@/stores/x"\n');
    expect(e.map((x) => x.typeOnly)).toEqual([true]);
  });
});

describe("frontend layers", () => {
  it("classifies every source file", () => {
    expect(sources.filter((f) => layerOf(f) === null)).toEqual([]);
  });

  it("classifies every @/ specifier", () => {
    const unknown = edges
      .filter((e) => layerOf(e.to) === null && !e.to.startsWith("assets/"))
      .map((e) => `${e.from}:${e.line} -> @/${e.to}`);
    expect(unknown).toEqual([]);
  });

  it("imports only downward, except the registry edge and listed debt", () => {
    const bad: string[] = [];
    const used = new Set<DebtLine>();
    for (const e of valueEdges) {
      const from = layerOf(e.from);
      const to = layerOf(e.to);
      if (from === null || to === null || from >= to) continue;
      if (isRegistryEdge(e)) continue;
      const line = debtLine(e);
      if (line) {
        used.add(line);
        continue;
      }
      bad.push(
        `${e.from}:${e.line} (layer ${from}) -> @/${e.to} (layer ${to})`,
      );
    }
    expect(bad).toEqual([]);
    const stale = DEBT.filter((d) => !used.has(d));
    expect(stale, "debt lines matching no edge").toEqual([]);
  });

  it("keeps stores/ to the allowlist plus listed debt", () => {
    const files = readdirSync(join(SRC, "stores"))
      .filter((f) => /\.tsx?$/.test(f) && !/\.test\./.test(f))
      .map((f) => f.replace(/\.tsx?$/, ""));
    const allowed = new Set([...STORES_ALLOWED, ...Object.keys(STORES_DEBT)]);
    expect(files.filter((f) => !allowed.has(f))).toEqual([]);
    const stale = Object.keys(STORES_DEBT).filter((f) => !files.includes(f));
    expect(stale, "stores debt entries with no file").toEqual([]);
  });

  it("imports kind.ts only from workspace/kinds.ts, and @/workspace as a type from kind.ts", () => {
    const bad: string[] = [];
    for (const e of valueEdges) {
      if (/(^|\/)kind$/.test(noExt(e.to)) && e.from !== "workspace/kinds.ts") {
        bad.push(`${e.from}:${e.line} imports @/${e.to} at runtime`);
      }
    }
    for (const e of valueEdges) {
      if (
        /^features\/[^/]+\/kind\.tsx?$/.test(e.from) &&
        under(e.to, "workspace")
      ) {
        bad.push(`${e.from}:${e.line} imports @/${e.to} as a value`);
      }
    }
    expect(bad).toEqual([]);
  });
});
