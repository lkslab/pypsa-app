import { PasswordInput } from "@/components/password-input"
import { Input } from "@/components/ui/input"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import type { SettingField } from "@/lib/api/types"
import { humanize } from "@/lib/format"

interface SettingControlProps {
  field: SettingField
  /** The text in the box; booleans and enumerations ignore it and show the field's value. */
  draft: string
  onDraft: (text: string) => void
  /** Writes `value` at once: the switch and the select. */
  onChange: (value: boolean | string) => void
  /** The text controls finished editing: blur or Enter. */
  onCommit: () => void
  disabled: boolean
  invalid: boolean
}

/** The control a field's type calls for. It holds no state of its own. */
export function SettingControl({
  field,
  draft,
  onDraft,
  onChange,
  onCommit,
  disabled,
  invalid,
}: SettingControlProps) {
  const label = field.label
  const options = field.options ?? []
  switch (field.control) {
    case "boolean":
      return (
        <Switch
          aria-label={label}
          checked={field.value === true}
          onCheckedChange={(checked) => onChange(checked)}
          disabled={disabled}
        />
      )
    case "enumeration":
      return (
        <Select
          value={typeof field.value === "string" ? field.value : null}
          onValueChange={(v) => v && onChange(v)}
          items={options.map((o) => ({ value: o, label: humanize(o) }))}
          disabled={disabled}
        >
          <SelectTrigger
            aria-label={label}
            aria-invalid={invalid}
            className="h-9 w-full rounded-md data-[size=default]:h-9 disabled:bg-input/50 dark:disabled:bg-input/80"
          >
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {options.map((option) => (
              <SelectItem key={option} value={option}>
                {humanize(option)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )
    case "json":
      return (
        <Textarea
          aria-label={label}
          aria-invalid={invalid}
          className="max-w-xl font-mono text-xs"
          value={draft}
          disabled={disabled}
          onChange={(e) => onDraft(e.target.value)}
          onBlur={onCommit}
        />
      )
    case "secret":
      return (
        <div className="max-w-sm">
          <PasswordInput
            aria-label={label}
            aria-invalid={invalid}
            autoComplete="off"
            value={draft}
            placeholder={field.is_set && draft === "" ? "Saved" : undefined}
            disabled={disabled}
            onChange={onDraft}
            onBlur={onCommit}
            onKeyDown={(e) => e.key === "Enter" && onCommit()}
          />
        </div>
      )
    default:
      return (
        <Input
          aria-label={label}
          aria-invalid={invalid}
          className="max-w-sm"
          type={field.control === "integer" || field.control === "number" ? "number" : "text"}
          value={draft}
          disabled={disabled}
          onChange={(e) => onDraft(e.target.value)}
          onBlur={onCommit}
          onKeyDown={(e) => e.key === "Enter" && onCommit()}
        />
      )
  }
}
