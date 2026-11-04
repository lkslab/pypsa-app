/** The server rejects a shorter password with a 422, so forms gate on it first. */
export const MIN_PASSWORD = 8

/** The length rule every password form shares. */
export function isValidPassword(value: string): boolean {
  return value.length >= MIN_PASSWORD
}
