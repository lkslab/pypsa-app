import { Link } from "react-router"
import { buttonVariants } from "@/components/ui/button-variants"
import { cn } from "@/lib/utils"
import { modelsTarget } from "@/lib/model-names"
import { useAuth } from "@/stores/auth"
import { openSettings } from "@/stores/dialogs"

/**
 * Points a user who may change the model settings at them (the Settings dialog
 * in local mode, the admin models page otherwise), else tells them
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
    const target = modelsTarget(deploymentMode)
    const classes = cn(
      variant === "button"
        ? buttonVariants({ variant: "outline", size: "xs" })
        : "underline underline-offset-2",
      className,
    )
    if (target.kind === "dialog") {
      return (
        <button type="button" className={classes} onClick={() => openSettings(target.section)}>
          {link}
        </button>
      )
    }
    return (
      <Link to={target.to} className={classes}>
        {link}
      </Link>
    )
  }
  return <span className={className}>{ask}</span>
}
