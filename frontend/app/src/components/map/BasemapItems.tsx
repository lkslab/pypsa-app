/** The basemap radio rows for a caller's `DropdownMenuContent`. */
import {
  DropdownMenuGroup,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
} from "@/components/ui/dropdown-menu"
import { BASEMAPS, isBasemap, type Basemap } from "./basemap"

const LABEL: Record<Basemap, string> = { light: "Light", dark: "Dark", none: "None" }

export function BasemapItems({
  value,
  onChange,
}: {
  value: Basemap
  onChange: (basemap: Basemap) => void
}) {
  return (
    <>
      {/* GroupLabel must sit inside a Group or Base UI throws (error #31). */}
      <DropdownMenuGroup>
        <DropdownMenuLabel>Basemap</DropdownMenuLabel>
      </DropdownMenuGroup>
      <DropdownMenuRadioGroup
        value={value}
        onValueChange={(v) => {
          if (isBasemap(v)) onChange(v)
        }}
      >
        {BASEMAPS.map((b) => (
          <DropdownMenuRadioItem key={b} value={b}>
            {LABEL[b]}
          </DropdownMenuRadioItem>
        ))}
      </DropdownMenuRadioGroup>
    </>
  )
}
