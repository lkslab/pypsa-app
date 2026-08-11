import { create } from "zustand"

/** The states the task API reports. Celery's own set, so nothing is dropped. */
export type TaskState = "PENDING" | "STARTED" | "PROGRESS" | "RETRY" | "SUCCESS" | "FAILURE" | "REVOKED"

/** Whether a task is still going, and so counts towards the shell's activity. */
export const isRunningTask = (state: TaskState) =>
  state === "PENDING" || state === "STARTED" || state === "PROGRESS" || state === "RETRY"

export interface TaskEntry {
  id: string
  label: string
  state: TaskState
  message?: string | null
  current?: number | null
  total?: number | null
  error?: string | null
  startedAt: number
  finishedAt?: number
}

interface TaskStore {
  tasks: Record<string, TaskEntry>
  upsert: (task: TaskEntry) => void
  patch: (id: string, patch: Partial<TaskEntry>) => void
  remove: (id: string) => void
  clearFinished: () => void
}

export const useTaskStore = create<TaskStore>((set) => ({
  tasks: {},
  upsert: (task) => set((s) => ({ tasks: { ...s.tasks, [task.id]: task } })),
  patch: (id, patch) =>
    set((s) => (s.tasks[id] ? { tasks: { ...s.tasks, [id]: { ...s.tasks[id], ...patch } } } : s)),
  remove: (id) =>
    set((s) => {
      const { [id]: _, ...rest } = s.tasks
      return { tasks: rest }
    }),
  clearFinished: () =>
    set((s) => ({
      tasks: Object.fromEntries(
        Object.entries(s.tasks).filter(([, t]) => isRunningTask(t.state)),
      ),
    })),
}))

export const useActiveTaskCount = () =>
  useTaskStore(
    (s) => Object.values(s.tasks).filter((t) => isRunningTask(t.state)).length,
  )
