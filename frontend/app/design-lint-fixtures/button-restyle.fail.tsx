// Expect: shadcn/no-restyle
// The Button contract denies colour overrides.
import { Button } from "@/components/ui/button"

export function ButtonRestyle() {
  return <Button className="bg-destructive font-bold">restyled</Button>
}
