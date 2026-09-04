/**
 * The workspace domain's public surface: the content page a workspace tab
 * renders and the frame the app shell wraps around it. The routed shell is only
 * ever reached through App.tsx's own dynamic import() and stays off this barrel
 * so that lazy chunk keeps splitting.
 */
export { default as WorkspacePage } from "./WorkspacePage"
export { WorkspaceFrame, ChatToggle } from "./WorkspaceFrame"
