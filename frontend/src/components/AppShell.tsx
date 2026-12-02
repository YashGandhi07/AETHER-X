"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";

import { useAuth } from "@/lib/auth";

import { ActionsIcon, BenchmarkIcon, DashboardIcon, DevicesIcon, HistoryIcon, SettingsIcon } from "./Icons";

export const NAV_ITEMS = [
  { href: "/", label: "Dashboard", short: "Dashboard", icon: DashboardIcon },
  { href: "/devices", label: "Devices", short: "Devices", icon: DevicesIcon },
  { href: "/actions", label: "Actions", short: "Actions", icon: ActionsIcon },
  { href: "/benchmarks", label: "Benchmarks", short: "Benchmarks", icon: BenchmarkIcon },
  { href: "/telemetry", label: "Telemetry History", short: "History", icon: HistoryIcon },
  { href: "/settings", label: "Settings", short: "Settings", icon: SettingsIcon },
] as const;

export function isActive(href: string, pathname: string): boolean {
  return href === "/" ? pathname === "/" : pathname === href || pathname.startsWith(`${href}/`);
}

function NavList({ pathname, compact }: { pathname: string; compact?: boolean }) {
  return (
    <ul className="nav-list">
      {NAV_ITEMS.map(({ href, label, short, icon: NavIcon }) => (
        <li key={href}>
          <Link href={href} className="nav-link" aria-current={isActive(href, pathname) ? "page" : undefined}>
            <NavIcon />
            <span>{compact ? short : label}</span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

function Brand() {
  return (
    <Link href="/" className="brand" aria-label="NORTHFLINT dashboard home">
      <span className="brand-mark" aria-hidden="true">NF</span>
      <span>
        NORTHFLINT
        <small>Local control center</small>
      </span>
    </Link>
  );
}

/** Sign-in state, shown in the sidebar (desktop) or the header (phones). */
function Account({ compact }: { compact?: boolean }) {
  const { state, session, logout } = useAuth();
  if (state.status !== "ready") return null;
  if (session) {
    return compact ? (
      <button type="button" className="button button-ghost button-small mobile-account" onClick={() => void logout()}>
        Sign out
      </button>
    ) : (
      <div className="account">
        <span>Signed in as <strong>{session.username}</strong></span>
        <button type="button" className="button button-ghost button-small" onClick={() => void logout()}>Sign out</button>
      </div>
    );
  }
  return compact ? (
    <Link href="/login" className="mobile-account">Sign in</Link>
  ) : (
    <div className="account">
      <span>{state.session.owner_initialized ? "Not signed in" : "No owner account yet"}</span>
      <Link href="/login">{state.session.owner_initialized ? "Sign in" : "Set up"}</Link>
    </div>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname() ?? "/";
  return (
    <div className="shell">
      <a href="#main" className="skip-link">Skip to content</a>
      <aside className="sidebar">
        <Brand />
        <nav aria-label="Primary">
          <NavList pathname={pathname} />
        </nav>
        <div className="sidebar-footer">
          <Account />
          <p>Local only. The backend accepts requests from this machine only.</p>
        </div>
      </aside>
      <header className="mobile-header">
        <Brand />
        <Account compact />
      </header>
      <main id="main" className="main" tabIndex={-1}>
        {children}
      </main>
      <nav className="tabbar" aria-label="Primary (mobile)">
        <NavList pathname={pathname} compact />
      </nav>
    </div>
  );
}
