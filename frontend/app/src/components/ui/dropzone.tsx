import { UploadCloud } from "lucide-react"
import { FileUpload, FileUploadDropzone } from "@/components/ui/file-upload"
import { toast } from "@/lib/api/queries"

interface DropzoneProps {
  /** Comma-separated extensions or MIME types, e.g. ".nc,.h5,.xlsx". */
  accept: string
  /** Optional client-side size ceiling, rejected with a toast when exceeded. */
  maxSizeMb?: number
  /** Fires with the accepted files once they pass the accept and size checks. */
  onFiles: (files: File[]) => void
  disabled?: boolean
}

/**
 * A single drop-or-click file picker over the file-upload primitive. Rejections
 * surface as a toast so the caller only ever sees files that pass its checks.
 */
export function Dropzone({ accept, maxSizeMb, onFiles, disabled }: DropzoneProps) {
  return (
    <FileUpload
      accept={accept}
      maxSize={maxSizeMb ? maxSizeMb * 1024 * 1024 : undefined}
      disabled={disabled}
      onAccept={onFiles}
      onFileReject={(_file, message) => toast.error(message)}
    >
      <FileUploadDropzone>
        <UploadCloud className="size-6 text-muted-foreground" />
        <div className="text-sm">
          <span className="font-medium">Drop a file</span> or click to browse
        </div>
        <div className="text-xs text-muted-foreground">{accept} files</div>
      </FileUploadDropzone>
    </FileUpload>
  )
}
