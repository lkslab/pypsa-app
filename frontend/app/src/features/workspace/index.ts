/**
 * The workspace domain's public surface is the content page a workspace tab
 * renders and the frame the app shell wraps around it. The routed shell
 * stays off this barrel, reached only through App.tsx's own dynamic
 * import(), so that lazy chunk keeps splitting.
 */
export { default as WorkspacePage } from "./WorkspacePage"
export { WorkspaceFrame, ChatToggle } from "./WorkspaceFrame"
