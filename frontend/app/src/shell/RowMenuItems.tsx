import { ContextMenuItem } from "@/components/ui/context-menu"
import type { RowMenuItem } from "@/workspace"

/** The context-menu entries for a row or group menu. */
export function RowMenuItems({ menu }: { menu: readonly RowMenuItem[] }) {
  return menu.map((item) => (
    <ContextMenuItem
      key={item.label}
      variant={item.destructive ? "destructive" : "default"}
      onClick={item.onSelect}
    >
      <item.icon className="size-4" />
      {item.label}
    </ContextMenuItem>
  ))
}
