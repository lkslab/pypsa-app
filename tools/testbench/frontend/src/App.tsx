import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { BrowserRouter, Route, Routes } from "react-router"
import { SessionPage } from "@/features/session"
import { SessionsPage } from "@/features/sessions"
import { TriggersPage } from "@/features/triggers"

/** The route table, exported for tests. */
export function AppRoutes() {
  return (
    <Routes>
      <Route path="/" element={<SessionsPage />} />
      <Route path="/sessions/:sessionId" element={<SessionPage />} />
      <Route path="/triggers" element={<TriggersPage />} />
    </Routes>
  )
}

const queryClient = new QueryClient()

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <AppRoutes />
      </BrowserRouter>
    </QueryClientProvider>
  )
}
