/**
 * Trailing breadcrumb segments for the shell header. Pages publish their own
 * tail via useBreadcrumb, the header derives the root crumb from the pathname.
 */
import { useEffect } from "react"
import { create } from "zustand"

export interface BreadcrumbSegment {
  label: string
  href?: string
}

interface BreadcrumbStore {
  segments: BreadcrumbSegment[]
}

export const useBreadcrumbStore = create<BreadcrumbStore>()(() => ({
  segments: [],
}))

/** Publish trailing segments while the page is mounted, clear when it leaves. */
export function useBreadcrumb(segments: BreadcrumbSegment[]): void {
  // A serialized key keeps inline array literals from re-firing the effect.
  const key = JSON.stringify(segments)
  useEffect(() => {
    useBreadcrumbStore.setState({ segments: JSON.parse(key) as BreadcrumbSegment[] })
    return () => useBreadcrumbStore.setState({ segments: [] })
  }, [key])
}

/** The current trailing segments, for the shell header. */
export const useBreadcrumbSegments = (): BreadcrumbSegment[] =>
  useBreadcrumbStore((s) => s.segments)
