/**
 * The `setup` project: sign in once, park the session, and let every journey
 * start already authenticated.
 *
 * It drives the real login form rather than injecting a cookie, so the stored
 * session is one the app itself issued. The form selectors are spelled out
 * again in `tests/journey1-login.spec.ts` on purpose, because journey 1 *is* the
 * login journey and has to exercise the form step by step, not through a helper.
 */
import { expect, test as setup } from "@playwright/test"
import { STORAGE_STATE } from "../playwright.config"
import { E2E_USER, ensureUser } from "./api"

setup("authenticate", async ({ page, request }) => {
  // Before the browser opens /login, because that page bounces to /setup while
  // the stack has no admin yet.
  await ensureUser(request)

  await page.goto("/login")
  await page.getByLabel("Username or email").fill(E2E_USER.username)
  await page.getByLabel("Password", { exact: true }).fill(E2E_USER.password)
  await page.getByRole("button", { name: "Sign in", exact: true }).click()

  // The shell only renders for an authenticated session, so seeing it is what
  // proves the cookie about to be saved is good.
  await expect(page.getByRole("link", { name: "PyPSA App" })).toBeVisible()

  await page.context().storageState({ path: STORAGE_STATE })
})
