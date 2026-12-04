/** A masked password field, used everywhere instead of a bare `type="password"` Input so the reveal toggle and length rule live in one place. */
import { useState } from "react"
import { Eye, EyeOff } from "lucide-react"
import { MIN_PASSWORD, isValidPassword } from "@/components/password-rule"
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field"
import {
  InputGroup,
  InputGroupAddon,
  InputGroupButton,
  InputGroupInput,
} from "@/components/ui/input-group"

interface PasswordInputProps {
  id?: string
  value: string
  onChange: (value: string) => void
  placeholder?: string
  autoFocus?: boolean
  autoComplete?: string
  disabled?: boolean
  onBlur?: () => void
  onKeyDown?: (event: React.KeyboardEvent<HTMLInputElement>) => void
  "aria-label"?: string
  "aria-invalid"?: boolean
}

export function PasswordInput({
  id,
  value,
  onChange,
  placeholder,
  autoFocus,
  autoComplete,
  disabled,
  onBlur,
  onKeyDown,
  "aria-label": ariaLabel,
  "aria-invalid": ariaInvalid,
}: PasswordInputProps) {
  const [visible, setVisible] = useState(false)

  return (
    <InputGroup>
      <InputGroupInput
        id={id}
        type={visible ? "text" : "password"}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        autoFocus={autoFocus}
        autoComplete={autoComplete}
        disabled={disabled}
        onBlur={onBlur}
        onKeyDown={onKeyDown}
        aria-label={ariaLabel}
        aria-invalid={ariaInvalid}
      />
      <InputGroupAddon align="inline-end">
        <InputGroupButton
          size="icon-xs"
          className="relative after:absolute after:-inset-2.5 md:after:hidden"
          aria-label={visible ? "Hide password" : "Show password"}
          onClick={() => setVisible((v) => !v)}
        >
          {visible ? <EyeOff /> : <Eye />}
        </InputGroupButton>
      </InputGroupAddon>
    </InputGroup>
  )
}

interface PasswordFieldProps {
  id: string
  label: string
  value: string
  onChange: (value: string) => void
  autoComplete?: string
  autoFocus?: boolean
  error?: string | null
}

/** A labelled password input that states the length rule, turning it into an error once the value falls short. */
export function PasswordField({
  id,
  label,
  value,
  onChange,
  autoComplete,
  autoFocus,
  error,
}: PasswordFieldProps) {
  const tooShort = value.length > 0 && !isValidPassword(value)
  const hint = `At least ${MIN_PASSWORD} characters.`
  return (
    <Field>
      <FieldLabel htmlFor={id}>{label}</FieldLabel>
      <PasswordInput
        id={id}
        value={value}
        onChange={onChange}
        autoComplete={autoComplete}
        autoFocus={autoFocus}
        aria-invalid={tooShort || !!error}
      />
      {tooShort ? (
        <FieldError>{hint}</FieldError>
      ) : error ? (
        <FieldError>{error}</FieldError>
      ) : (
        <FieldDescription>{hint}</FieldDescription>
      )}
    </Field>
  )
}
