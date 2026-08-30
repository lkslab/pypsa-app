/**
 * Journey 1: a signed-out visitor logs in and reaches the networks list.
 *
 * The one journey that must start anonymous, so it throws away the session the
 * `setup` project stored. Journeys 2 and 3 simply omit this `test.use` and
 * inherit it.
 */
import { expect, test } from "@playwright/test"
import { E2E_USER, ensureUser } from "../helpers/api"

test.use({ storageState: { cookies: [], origins: [] } })

test("logging in from the landing page lands on the networks list", async ({ page, request }) => {
  // The stack may be cold. Without an admin, /login bounces to /setup.
  await ensureUser(request)

  // Anonymous, the shell's auth gate sends the root route to the login form.
  await page.goto("/")
  await expect(page).toHaveURL(/\/login/)
  await expect(page.getByRole("heading", { name: "Login to your account" })).toBeVisible()

  await page.getByLabel("Username or email").fill(E2E_USER.username)
  await page.getByLabel("Password", { exact: true }).fill(E2E_USER.password)
  await page.getByRole("button", { name: "Login", exact: true }).click()

  // `next` was "/", which the route table redirects to the projects list.
  await expect(page).toHaveURL(/\/projects$/)
  await expect(page.getByRole("link", { name: "PyPSA App" })).toBeVisible()

  await page.getByRole("link", { name: "Networks" }).click()
  await expect(page).toHaveURL(/\/networks$/)
  await expect(page.getByRole("heading", { name: "Networks", level: 1 })).toBeVisible()

  // The list surface itself, whichever it is: the table holds the rows when the
  // stack has networks and the empty state when it does not, and the count line
  // sits under both. A warm stack may hold data, so neither is asserted away.
  await expect(page.getByRole("table")).toBeVisible()
  await expect(page.getByText(/^\d+ networks?\b/)).toBeVisible()
})
