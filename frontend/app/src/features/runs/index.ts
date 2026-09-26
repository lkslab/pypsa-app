/**
 * The runs domain's public surface is the chip other domains embed and
 * run-completion notices. RunPage and the shell's run confirms stay off this
 * barrel, reached only through their own dynamic import() so those lazy chunks
 * keep splitting (RunPage is the run tab's content).
 */
export { RunChip } from "./RunChip"
export { useRunCompletionNotices } from "./use-run-notices"
