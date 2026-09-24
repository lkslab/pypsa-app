// Expect: shadcn/no-restyle
// The Button contract denies shape overrides; shape="pill" carries the round.
import { Button } from "@/components/ui/button"

export function ButtonShape() {
  return <Button className="rounded-full">restyled</Button>
}
