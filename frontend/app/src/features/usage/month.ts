/** The current calendar month in UTC as `YYYY-MM`. */
export function currentUtcMonth(): string {
  return new Date().toISOString().slice(0, 7)
}
