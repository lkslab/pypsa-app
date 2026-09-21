/**
 * A project file, read-only — reachable by URL only
 * (`/projects/:projectId/files/<path>`, see `stores/tabs.ts`), no browser UI
 * links here yet. A `.md`/`.markdown` path renders through the same Tiptap
 * renderer a report uses, at the report page's own layout, but with none of
 * `ReportEditor`'s authoring surface: no title input, no autosave, no ToC.
 * Anything else dumps as preformatted text. A plot or figure directive inside
 * the markdown still needs the contexts `ReportTab` supplies its node views —
 * the project id is already in the URL, so both mount unconditionally rather
 * than degrading (`FigureNodeView`'s own "no project" placeholder is for a
 * directive that names none of its own, not for this tab ever lacking one).
 */
import { useEffect, useState } from "react"
import type { Editor } from "@tiptap/core"
import { EditorContent } from "@tiptap/react"
import { useParams } from "react-router"
import { DetailSkeleton } from "@/components/skeletons"
import { ErrorState } from "@/components/list-rows"
import { useWorkdirFile } from "@/lib/api/queries"
import { useTabEntry } from "@/stores/tab-context"
import { newReportEditor } from "./doc/editor"
import { PlotDataProvider } from "./plot-data"
import { ReportProjectContext } from "./report-context"

const MARKDOWN_PATH = /\.(md|markdown)$/i

function MarkdownFile({ projectId, content }: { projectId: string; content: string }) {
  const [editor, setEditor] = useState<Editor | null>(null)

  useEffect(() => {
    const created = newReportEditor({ content, editable: false })
    setEditor(created)
    return () => created.destroy()
  }, [content])

  if (!editor) return <DetailSkeleton />
  return (
    <PlotDataProvider>
      <ReportProjectContext.Provider value={projectId}>
        <div className="h-full min-h-0 overflow-y-auto">
          <div className="report-doc mx-auto px-8 py-10">
            <EditorContent editor={editor} />
          </div>
        </div>
      </ReportProjectContext.Provider>
    </PlotDataProvider>
  )
}

export default function FileTab() {
  const { entry } = useTabEntry()
  const { projectId } = useParams()
  const path = entry.desc.kind === "file" ? entry.desc.path : undefined
  const { data: content, isLoading, error, refetch } = useWorkdirFile(projectId, path)

  if (!projectId || !path) return null

  if (error) {
    return (
      <div className="h-full min-h-0 overflow-y-auto p-6">
        <ErrorState error={error} onRetry={() => void refetch()} className="rounded-lg border p-6" />
      </div>
    )
  }
  if (isLoading || content === undefined) return <DetailSkeleton />

  if (MARKDOWN_PATH.test(path)) return <MarkdownFile projectId={projectId} content={content} />

  return (
    <div className="h-full min-h-0 overflow-y-auto p-6">
      <pre className="whitespace-pre-wrap font-mono text-sm">{content}</pre>
    </div>
  )
}
