/**
 * The console's shared 44px header bar, a breadcrumb slot on the left, and
 * caller-supplied controls plus the theme toggle on the right.
 */
import { useEffect, useState, type ReactNode } from "react"
import { Moon, Sun } from "lucide-react"
import { NavLink } from "react-router"
import { Button } from "@/components/ui/button"

const STORAGE_KEY = "testbench-theme"

type Theme = "light" | "dark"

function storedTheme(): Theme | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    return raw === "dark" || raw === "light" ? raw : null
  } catch {
    return null // unreadable storage, fall through to the system preference
  }
}

function systemTheme(): Theme {
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"
}

/** Persisted light/dark state, defaulting to the OS preference. */
function useTheme() {
  const [theme, setTheme] = useState<Theme>(() => storedTheme() ?? systemTheme())

  useEffect(() => {
    document.documentElement.classList.toggle("dark", theme === "dark")
  }, [theme])

  const toggle = () => {
    setTheme((current) => {
      const next: Theme = current === "dark" ? "light" : "dark"
      try {
        localStorage.setItem(STORAGE_KEY, next)
      } catch {
        // unwritable storage, the choice just won't persist
      }
      return next
    })
  }

  return { theme, toggle }
}

const NAV = [
  { to: "/", label: "Sessions", end: true },
  { to: "/triggers", label: "Triggers", end: false },
]

interface HeaderProps {
  breadcrumb: ReactNode
  children?: ReactNode
}

export function Header({ breadcrumb, children }: HeaderProps) {
  const { theme, toggle } = useTheme()

  return (
    <header className="flex h-11 shrink-0 items-center justify-between gap-2 border-b border-border bg-chrome px-3">
      <div className="flex min-w-0 items-center gap-2 truncate text-sm font-medium">{breadcrumb}</div>
      <nav aria-label="Main" className="flex items-center gap-3 text-sm">
        {NAV.map(({ to, label, end }) => (
          <NavLink
            key={to}
            to={to}
            end={end}
            className={({ isActive }) =>
              isActive ? "font-medium text-foreground" : "text-muted-foreground hover:text-foreground"
            }
          >
            {label}
          </NavLink>
        ))}
      </nav>
      <div className="flex items-center gap-2">
        {children}
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
          onClick={toggle}
        >
          {theme === "dark" ? <Sun /> : <Moon />}
        </Button>
      </div>
    </header>
  )
}
