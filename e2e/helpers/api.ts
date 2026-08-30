/**
 * The few HTTP calls a journey makes outside the browser: bootstrapping the
 * account it then signs in with, and nothing else. Everything a journey asserts
 * goes through the rendered UI.
 */
import type { APIRequestContext } from "@playwright/test"

/**
 * The stack's shared test admin.
 *
 * `POST /api/v1/auth/setup` creates the *first* admin and answers 409 forever
 * after, so only one credential set can ever own a given stack — and the
 * integration suite bootstraps the very same one. These values are copied
 * verbatim from `BOOTSTRAP_USER` in `tests/integration/conftest.py`; change one
 * and you must change the other, or whichever suite runs second cannot log in.
 */
export const E2E_USER = {
  username: "testadmin",
  email: "test-admin@example.com",
  password: "integration-test-password",
} as const

/**
 * Make sure the stack has its admin, whoever got there first.
 *
 * A cold stack answers 201. A warm one — a re-run, or one the integration suite
 * already touched — answers 409, which is the expected path rather than an
 * error. Must run before a browser opens `/login`, because the login page
 * bounces to `/setup` while no admin exists.
 */
export async function ensureUser(request: APIRequestContext): Promise<void> {
  const response = await request.post("/api/v1/auth/setup", { data: E2E_USER })
  const status = response.status()
  if (status === 201 || status === 409) return
  throw new Error(
    `POST /api/v1/auth/setup answered ${status}: ${(await response.text()).slice(0, 500)}`,
  )
}
