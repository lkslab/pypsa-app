import { Link } from "react-router"
import { buttonVariants } from "@/components/ui/button-variants"
import { cn } from "@/lib/utils"
import { modelsPath } from "@/lib/model-names"
import { useAuth } from "@/stores/auth"

/**
 * Links to the model settings for a user who may change them, else tells them
 * to ask an admin. `className` is layout only: the link carries its own underline,
 * or, as `variant="button"`, the small outline button look of a sibling action.
 */
export function ModelSettingsHint({
  link,
  ask,
  className,
  variant = "link",
}: {
  link: string
  ask: string
  className?: string
  variant?: "link" | "button"
}) {
  const { canConfigureModels, deploymentMode } = useAuth()
  if (canConfigureModels) {
    return (
      <Link to={modelsPath(deploymentMode)} className={cn(
          variant === "button"
            ? buttonVariants({ variant: "outline", size: "xs" })
            : "underline underline-offset-2",
          className,
        )}>
        {link}
      </Link>
    )
  }
  return <span className={className}>{ask}</span>
}
