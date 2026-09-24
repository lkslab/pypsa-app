// Expect: shadcn/no-restyle
// IconButton forwards className to Button, so it inherits Button's contract and
// a colour override is flagged; variant="muted" carries the quiet tone.
import { IconButton } from "@/components/icon-button"
import { Copy } from "lucide-react"

export function IconButtonRestyle() {
  return (
    <IconButton label="Copy" className="text-muted-foreground">
      <Copy />
    </IconButton>
  )
}
