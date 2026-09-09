/**
 * The workspace Context tab: what one assistant session has read and written,
 * as a list of files that open beside it. Opened by the chat's Context button
 * and by a session's first message, which is when the frame splits into tabs
 * on the left and the chat on the right. One tab per session, keyed by the
 * store, and empty until the agent touches a file.
 */
import { useParams } from "react-router"
import { ContextPanel } from "./ContextPanel"
import { useTabEntry } from "@/stores/tab-context"

export default function ContextTab() {
  const { projectId } = useParams()
  const { entry } = useTabEntry()
  if (entry.desc.kind !== "context" || !projectId) return null
  return <ContextPanel sessionId={entry.desc.sessionId} projectId={projectId} />
}
