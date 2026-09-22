// Expect: clean
// IconButton forwards className to Button but is exempt via
// settings.shadcn.ignoreImports, so a colour override passes.
import { IconButton } from "@/components/icon-button"
import { Copy } from "lucide-react"

export function IconButtonExempt() {
  return (
    <IconButton label="Copy" className="text-muted-foreground">
      <Copy />
    </IconButton>
  )
}
