// Expect: shadcn/no-restyle
// The Button contract denies effects overrides; reveal opacity belongs on a wrapper.
import { Button } from "@/components/ui/button"

export function ButtonEffects() {
  return <Button className="opacity-50">restyled</Button>
}
