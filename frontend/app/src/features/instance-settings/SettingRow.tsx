import { useRef, useState } from "react"
import { ApiError } from "@/lib/api/errors"
import { useResetSetting, useWriteSetting } from "@/lib/api/queries"
import type { SettingField } from "@/lib/api/types"
import { humanize } from "@/lib/format"
import { Button } from "@/components/ui/button"
import { LockedHint } from "./LockedHint"
import { SettingControl } from "./SettingControl"

/** The text a text control shows for the field's value. */
function textOf(field: SettingField): string {
  const { value, control } = field
  if (value === null || value === undefined || control === "secret") return ""
  if (control === "json") return JSON.stringify(value, null, 2)
  return String(value)
}

function defaultText(field: SettingField): string {
  const { default: value } = field
  if (value === null || value === undefined || value === "") return "none"
  if (typeof value === "boolean") return value ? "on" : "off"
  if (field.control === "enumeration" && typeof value === "string") return humanize(value)
  return typeof value === "string" ? value : JSON.stringify(value)
}

/** The validator's sentence without the `<name>: ` the server puts in front of it. */
function refusalOf(error: ApiError, name: string): string {
  const prefix = `${name}: `
  return error.detail.startsWith(prefix) ? error.detail.slice(prefix.length) : error.detail
}

export function SettingRow({ field }: { field: SettingField }) {
  const write = useWriteSetting()
  const reset = useResetSetting()
  const current = textOf(field)
  const [draft, setDraft] = useState(current)
  const [seen, setSeen] = useState(current)
  const [error, setError] = useState<string | null>(null)
  // The text last sent, so Enter followed by the blur it causes writes once.
  const sent = useRef<string | null>(null)

  // A new value from the server (a save, a reset, a refetch) replaces the draft.
  if (current !== seen) {
    setSeen(current)
    setDraft(current)
    setError(null)
  }

  const disabled = field.locked || field.editable === "boot"

  const refuse = (e: unknown) => {
    if (e instanceof ApiError && e.status === 422) setError(refusalOf(e, field.name))
  }

  const send = (value: unknown, onDone?: () => void) => {
    const failed = sent.current
    write.mutate(
      { name: field.name, value },
      {
        onSuccess: onDone,
        onError: (e) => {
          refuse(e)
          if (!(e instanceof ApiError && e.status === 422) && sent.current === failed)
            sent.current = null
        },
      },
    )
  }

  const onDraft = (text: string) => {
    setDraft(text)
    setError(null)
    sent.current = null
  }

  const commit = () => {
    if (disabled || draft === current || sent.current === draft) return
    if (draft.trim() === "") {
      if (field.control === "secret") return
      if (field.nullable) {
        sent.current = draft
        send(null)
        return
      }
    }
    let value: unknown = draft
    if (field.control === "json" && draft.trim() !== "") {
      try {
        value = JSON.parse(draft)
      } catch {
        setError("Not valid JSON")
        return
      }
    }
    sent.current = draft
    send(value, field.control === "secret" ? () => setDraft("") : undefined)
  }

  return (
    <div className="flex flex-col gap-1.5 py-4 first:pt-0">
      <div className="flex flex-col">
        <span className="break-words text-sm font-medium">{field.label}</span>
        <code className="break-all font-mono text-2xs text-muted-foreground">{field.env_var}</code>
      </div>
      <p className="text-sm text-muted-foreground">{field.description}</p>
      <div className="flex items-center gap-2">
        <div className="min-w-0 max-w-sm flex-1">
          <SettingControl
            field={field}
            draft={draft}
            onDraft={onDraft}
            onChange={(value) => {
              setError(null)
              send(value)
            }}
            onCommit={commit}
            disabled={disabled}
            invalid={error !== null}
          />
        </div>
        {disabled ? <LockedHint field={field} /> : <span aria-hidden className="size-4 shrink-0" />}
      </div>
      {error && <p className="text-xs text-destructive">{error}</p>}
      <p className="flex flex-wrap items-center gap-x-1.5 text-xs text-muted-foreground">
        <span>Default {defaultText(field)}</span>
        {field.source === "override" && !disabled && (
          <>
            <span aria-hidden>·</span>
            <Button
              variant="link"
              size="xs"
              className="relative h-auto p-0 after:absolute after:-inset-y-3.5 after:-inset-x-2 md:after:hidden"
              onClick={() => {
                setError(null)
                reset.mutate(field.name, { onError: refuse })
              }}
            >
              Reset
            </Button>
          </>
        )}
        {field.editable === "restart" && (
          <>
            <span aria-hidden>·</span>
            <span>applies after a restart</span>
          </>
        )}
      </p>
    </div>
  )
}
