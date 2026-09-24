// Expect: shadcn/no-restyle
// The Badge contract denies shape overrides; the size axis carries the pill.
import { Badge } from "@/components/ui/badge"

export function BadgeRestyle() {
  return <Badge className="rounded-full">restyled</Badge>
}
