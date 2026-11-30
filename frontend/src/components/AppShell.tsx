"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";

import { BenchmarkIcon, DashboardIcon, DevicesIcon, HistoryIcon, SettingsIcon } from "./Icons";

export const NAV_ITEMS = [
  { href: "/", label: "Dashboard", short: "Dashboard", icon: DashboardIcon },
  { href: "/devices", label: "Devices", short: "Devices", icon: DevicesIcon },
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
    <Link href="/" className="brand" aria-label="AETHER X dashboard home">
      <span className="brand-mark" aria-hidden="true">AX</span>
      <span>
        AETHER X
        <small>Local control center</small>
      </span>
    </Link>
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
          Local development only. The backend accepts requests from this machine only.
        </div>
      </aside>
      <header className="mobile-header">
        <Brand />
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
