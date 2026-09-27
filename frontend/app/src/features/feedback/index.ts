/**
 * The feedback domain's public surface is the turn thumbs, embedded in
 * ChatMessage's action row. The Send-feedback dialog and the admin tab are
 * reached only through the shell's own dynamic import(), so those lazy chunks
 * keep splitting.
 */
export { TurnFeedback } from "./TurnFeedback"
