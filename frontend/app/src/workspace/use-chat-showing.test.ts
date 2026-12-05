/** The chat toggle's state, the desktop preference above `md` and the mobile view below. */
import { renderHook } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { DEFAULT_FRAME, type FrameState } from "./frame"
import { useTabStore } from "./store"
import { useChatShowing } from "./use-chat-showing"

const mobile = vi.hoisted(() => ({ value: false }))
vi.mock("@/hooks/use-mobile", () => ({ useIsMobile: () => mobile.value }))

const setFrame = (patch: Partial<FrameState>) =>
  useTabStore.setState((s) => ({ frame: { ...s.frame, ...patch } }))

describe("useChatShowing", () => {
  beforeEach(() => {
    mobile.value = false
    setFrame(DEFAULT_FRAME)
  })

  it("follows the desktop preference above md, ignoring the mobile view", () => {
    setFrame({ chat: true, mobileView: "editor" })
    expect(renderHook(() => useChatShowing()).result.current).toBe(true)
    setFrame({ chat: false, mobileView: "chat" })
    expect(renderHook(() => useChatShowing()).result.current).toBe(false)
  })

  it("follows the mobile view below md, ignoring the desktop preference", () => {
    mobile.value = true
    setFrame({ chat: true, mobileView: "editor" })
    expect(renderHook(() => useChatShowing()).result.current).toBe(false)
    setFrame({ chat: false, mobileView: "chat" })
    expect(renderHook(() => useChatShowing()).result.current).toBe(true)
  })
})
