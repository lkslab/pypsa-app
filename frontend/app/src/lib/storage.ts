/**
 * The one sanctioned path to raw localStorage — zustand persist stores are the
 * other. A private window, blocked site data, or a full quota all throw on
 * access rather than returning undefined, so every call here is guarded and
 * degrades to null / a no-op instead of taking down a render.
 */

export function readString(key: string): string | null {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

export function writeString(key: string, value: string): void {
  try {
    localStorage.setItem(key, value)
  } catch {
    // Storage access can be blocked entirely; the caller's state is the source of truth.
  }
}

export function readJson<T>(key: string, validate: (v: unknown) => v is T): T | null {
  const raw = readString(key)
  if (raw === null) return null
  try {
    const parsed: unknown = JSON.parse(raw)
    return validate(parsed) ? parsed : null
  } catch {
    return null
  }
}

export function writeJson(key: string, value: unknown): void {
  try {
    writeString(key, JSON.stringify(value))
  } catch {
    // e.g. a circular value; nothing the caller can do about it here.
  }
}
