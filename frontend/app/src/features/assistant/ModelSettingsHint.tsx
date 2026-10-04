import { Link } from "react-router"
import { modelsPath } from "@/lib/model-names"
import { useAuth } from "@/stores/auth"

/**
 * A pointer to where the assistant's models are configured: a link for a user
 * who may change them, plain text telling them to ask an admin otherwise.
 * Mirrors the model picker footer's own admin check, keep the two in sync.
 */
export function ModelSettingsHint({ link, ask, className }: { link: string; ask: string; className?: string }) {
  const { canAdminister, deploymentMode } = useAuth()
  if (canAdminister || deploymentMode === "local") {
    return (
      <Link to={modelsPath(deploymentMode)} className={className ?? "underline underline-offset-2"}>
        {link}
      </Link>
    )
  }
  return <span className={className}>{ask}</span>
}
