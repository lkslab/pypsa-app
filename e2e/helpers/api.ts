/**
 * The few HTTP calls a journey makes outside the browser: bootstrapping the
 * account it then signs in with, and nothing else. Everything a journey asserts
 * goes through the rendered UI.
 */
import { readFileSync } from "node:fs"
import path from "node:path"

import type { APIRequestContext } from "@playwright/test"

/** The stack's shared test admin, the same `stack_user.json` the integration suite reads. */
export const E2E_USER: { username: string; email: string; password: string } = JSON.parse(
  readFileSync(path.join(__dirname, "..", "..", "tests", "fixtures", "stack_user.json"), "utf8"),
)

/**
 * Make sure the stack has its admin, whoever got there first.
 *
 * A cold stack answers 201. A warm one (a re-run, or one the integration suite
 * already touched) answers 409, which is the expected path rather than an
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
