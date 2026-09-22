// Expect: shadcn/no-restyle
// The Button contract denies colour and font-weight overrides - visual identity
// comes from a variant, not className.
import { Button } from "@/components/ui/button"

export function ButtonRestyle() {
  return <Button className="bg-destructive font-bold">restyled</Button>
}
