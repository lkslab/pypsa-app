/**
 * The map lens' floating tool palette, mode switch, search, layer visibility
 * and basemap, fit-to-network. One bottom-centre pill so the chrome never
 * competes with the drawing for space.
 */
import { Hand, Lasso, Layers, Maximize, Search } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Input } from "@/components/ui/input"
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import type { BranchKey, branchKeys } from "./layers"
import type { MapMode } from "./selection"

export type Basemap = "light" | "dark" | "none"

const BASEMAP_LABEL: Record<Basemap, string> = {
  light: "Light",
  dark: "Dark",
  none: "None",
}

const HIT_CAP = 8

export function MapPalette(props: {
  mode: MapMode
  onMode: (m: MapMode) => void
  onFit: () => void
  search: {
    query: string
    onQuery: (q: string) => void
    hits: string[]
    onPick: (loc: string) => void
  }
  layers: {
    keys: ReturnType<typeof branchKeys>
    hidden: ReadonlySet<BranchKey>
    onToggle: (k: BranchKey) => void
    hasGeometry: boolean
    geometry: boolean
    onGeometry: (v: boolean) => void
    basemap: Basemap
    onBasemap: (b: Basemap) => void
  }
}) {
  const { mode, onMode, onFit, search, layers } = props
  const hits = search.hits.slice(0, HIT_CAP)

  return (
    <div className="absolute bottom-4 left-1/2 flex -translate-x-1/2 items-center gap-0.5 rounded-full border border-border bg-popover p-1 text-popover-foreground shadow-sm ring-1 ring-foreground/10 @max-3xl:bottom-9">
      <IconButton
        label="Pan"
        aria-pressed={mode === "pan"}
        variant={mode === "pan" ? "secondary" : "ghost"}
        size="icon-sm"
        shape="pill"
        className="max-md:size-11"
        onClick={() => onMode("pan")}
      >
        <Hand />
      </IconButton>
      <IconButton
        label="Lasso select"
        aria-pressed={mode === "lasso"}
        variant={mode === "lasso" ? "secondary" : "ghost"}
        size="icon-sm"
        shape="pill"
        className="max-md:size-11"
        onClick={() => onMode("lasso")}
      >
        <Lasso />
      </IconButton>

      <Popover>
        <PopoverTrigger
          render={<IconButton label="Search buses" variant="ghost" size="icon-sm" shape="pill" className="max-md:size-11" />}
        >
          <Search />
        </PopoverTrigger>
        <PopoverContent align="center" side="top">
          <Input
            placeholder="Search buses…"
            value={search.query}
            onChange={(e) => search.onQuery(e.target.value)}
            autoFocus
          />
          {hits.length > 0 && (
            <div className="flex flex-col">
              {hits.map((loc) => (
                <button
                  key={loc}
                  type="button"
                  className="rounded-md px-1.5 py-1 text-left text-sm hover:bg-muted"
                  onClick={() => search.onPick(loc)}
                >
                  {loc}
                </button>
              ))}
            </div>
          )}
        </PopoverContent>
      </Popover>

      <DropdownMenu>
        <DropdownMenuTrigger
          render={<IconButton label="Layers" variant="ghost" size="icon-sm" shape="pill" className="max-md:size-11" />}
        >
          <Layers />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="center" side="top">
          {layers.keys.map((k) => (
            <DropdownMenuCheckboxItem
              key={k.key}
              checked={!layers.hidden.has(k.key)}
              onCheckedChange={() => layers.onToggle(k.key)}
              closeOnClick={false}
            >
              {k.component}
              {k.carrier ? ` · ${k.carrier}` : ""}
            </DropdownMenuCheckboxItem>
          ))}
          {layers.hasGeometry && (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuCheckboxItem
                checked={layers.geometry}
                onCheckedChange={() => layers.onGeometry(!layers.geometry)}
                closeOnClick={false}
              >
                Real line paths
              </DropdownMenuCheckboxItem>
            </>
          )}
          <DropdownMenuSeparator />
          {/* GroupLabel must sit inside a Group or Base UI throws (error #31). */}
          <DropdownMenuGroup>
            <DropdownMenuLabel>Basemap</DropdownMenuLabel>
          </DropdownMenuGroup>
          <DropdownMenuRadioGroup
            value={layers.basemap}
            onValueChange={(v) => layers.onBasemap(v as Basemap)}
          >
            {(Object.keys(BASEMAP_LABEL) as Basemap[]).map((b) => (
              <DropdownMenuRadioItem key={b} value={b}>
                {BASEMAP_LABEL[b]}
              </DropdownMenuRadioItem>
            ))}
          </DropdownMenuRadioGroup>
        </DropdownMenuContent>
      </DropdownMenu>

      <IconButton
        label="Fit to network"
        variant="ghost"
        size="icon-sm"
        shape="pill"
        className="max-md:size-11"
        onClick={onFit}
      >
        <Maximize />
      </IconButton>
    </div>
  )
}
