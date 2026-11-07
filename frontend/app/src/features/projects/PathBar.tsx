/** Breadcrumb trail for the file chooser, doubling as a path input on demand. */
import { Fragment, useEffect, useState } from "react"
import {
  Breadcrumb,
  BreadcrumbItem,
  BreadcrumbLink,
  BreadcrumbList,
  BreadcrumbSeparator,
} from "@/components/ui/breadcrumb"
import { Input } from "@/components/ui/input"

export function PathBar({
  path,
  onNavigate,
}: {
  path: string
  onNavigate: (path: string) => void
}) {
  const [editing, setEditing] = useState(false)
  const [value, setValue] = useState(path)

  // Global, since the shortcut should work regardless of what currently has focus.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.key.toLowerCase() !== "l") return
      e.preventDefault()
      setValue(path)
      setEditing(true)
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [path])

  if (editing) {
    return (
      <Input
        aria-label="Path"
        autoFocus
        value={value}
        onChange={(e) => setValue(e.target.value)}
        onFocus={(e) => e.target.select()}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            // Otherwise Enter also submits an ancestor form, e.g. clone's "Clone and register".
            e.preventDefault()
            setEditing(false)
            onNavigate(value)
          } else if (e.key === "Escape") {
            // Otherwise Escape also closes the dialog this bar sits in.
            e.stopPropagation()
            setEditing(false)
          }
        }}
        onBlur={() => setEditing(false)}
        className="h-7 shrink-0 rounded-none border-0 font-mono text-xs"
      />
    )
  }

  const segments = path.split("/").filter(Boolean)

  return (
    <Breadcrumb className="min-w-0 shrink-0 border-b px-2 py-1">
      <BreadcrumbList className="flex-nowrap gap-1 text-xs">
        <BreadcrumbItem>
          <BreadcrumbLink role="link" onClick={() => onNavigate("/")} className="cursor-pointer">
            /
          </BreadcrumbLink>
        </BreadcrumbItem>
        {segments.map((segment, i) => (
          <Fragment key={i}>
            <BreadcrumbSeparator />
            <BreadcrumbItem>
              <BreadcrumbLink
                role="link"
                onClick={() => onNavigate("/" + segments.slice(0, i + 1).join("/"))}
                className="cursor-pointer"
              >
                {segment}
              </BreadcrumbLink>
            </BreadcrumbItem>
          </Fragment>
        ))}
        <li
          data-testid="path-trailing"
          className="min-w-4 flex-1 self-stretch"
          onClick={() => {
            setValue(path)
            setEditing(true)
          }}
        />
      </BreadcrumbList>
    </Breadcrumb>
  )
}
