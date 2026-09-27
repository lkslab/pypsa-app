/**
 * The feedback domain's public surface: the turn thumbs, embedded in
 * ChatMessage's action row, and the admin Feedback tab, embedded in
 * AdminPage like every other resource tab. The Send-feedback dialog is
 * reached only through the shell's own dynamic import() instead, so that
 * lazy chunk keeps splitting.
 */
export { TurnFeedback } from "./TurnFeedback"
export { FeedbackTab } from "./FeedbackTab"
