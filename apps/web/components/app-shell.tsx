"use client";

import Image from "next/image";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useRef, useState, useTransition, type ReactNode } from "react";
import { ThemeToggle } from "./theme-toggle";
import { InstallApp } from "./install-app";
import { NutritionReminder } from "./race-nutrition";
import { rememberedNavigationHref } from "../lib/dashboard-navigation";

const mobileLabels: Record<string, string> = { "/": "Статус", "/assistant": "Асистент", "/activities": "Активности", "/trainability": "Индекс", "/management": "Програма" };

const sections = [
  { href: "/", label: "Общ статус", icon: "overview" },
  { href: "/assistant", label: "ИИ асистент", icon: "assistant" },
  { href: "/activities", label: "Активности", icon: "calendar" },
  { href: "/trainability", label: "Индекс на тренираност", icon: "trend" },
  { href: "/speed", label: "Скорост и време", icon: "speed" },
  { href: "/energy", label: "Енергия и хранене", icon: "trend" },
  { href: "/response", label: "Стрес и възстановяване", icon: "response" },
  { href: "/learning", label: "Самообучение", icon: "trend" },
  { href: "/planning", label: "Профил за планиране", icon: "overview" },
  { href: "/management", label: "Седмична програма", icon: "calendar" },
  { href: "/management/outlook", label: "Дългосрочен план", icon: "trend" },
  { href: "/methods", label: "База от тренировъчни методи", icon: "methods" },
] as const;

function NavIcon({ name }: { name: string }) {
  const paths: Record<string, ReactNode> = {
    assistant: <><path d="M21 11a8 8 0 0 1-8 8H6l-4 3V11a9 9 0 0 1 19 0Z" /><path d="M7 10h10M7 14h6" /></>,
    overview: <><rect x="3" y="3" width="7" height="7" rx="1.5" /><rect x="14" y="3" width="7" height="7" rx="1.5" /><rect x="3" y="14" width="7" height="7" rx="1.5" /><rect x="14" y="14" width="7" height="7" rx="1.5" /></>,
    calendar: <><rect x="3" y="5" width="18" height="16" rx="2" /><path d="M7 3v4m10-4v4M3 11h18m-13 4h2m4 0h2" /></>,
    trend: <><path d="M3 4v16h18M6 15l5-5 4 3 6-8m-5 0h5v5" /></>,
    speed: <><path d="M5 19a9 9 0 1 1 14 0M12 12l4-4M7 17h10" /><circle cx="12" cy="12" r="1" /></>,
    response: <><path d="M3 12h4l3-7 4 14 3-7h4" /></>,
    bell: <><path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9m-8 12a2 2 0 0 0 4 0" /></>,
    methods: <><path d="M12 5v16M3 4h5a4 4 0 0 1 4 2 4 4 0 0 1 4-2h5v15h-5a4 4 0 0 0-4 2 4 4 0 0 0-4-2H3z" /></>,
  };
  return <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[name]}</svg>;
}

export function AppShell({ children, athlete }: { children: ReactNode; athlete: ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const [menuOpen, setMenuOpen] = useState(false);
  const [pending, startTransition] = useTransition();
  const [destinationLabel, setDestinationLabel] = useState("");
  const toggleRef = useRef<HTMLButtonElement>(null);
  if (pathname === "/connect/chatgpt" || pathname === "/login" || pathname.startsWith("/auth/") || pathname.startsWith("/join/")) return <>{children}</>;
  const closeMenu = () => setMenuOpen(false);
  const navigate = (href: string, label: string, event: { preventDefault: () => void }) => {
    closeMenu();
    let destination = href;
    try {
      const prefix = "onflows-view:";
      const current = `${window.location.pathname}${window.location.search}`;
      sessionStorage.setItem(`${prefix}${pathname}`, rememberedNavigationHref(pathname, current));
      destination = rememberedNavigationHref(href, sessionStorage.getItem(`${prefix}${href}`));
    } catch { /* Navigation also works when browser storage is disabled. */ }
    event.preventDefault();
    setDestinationLabel(label);
    startTransition(() => router.push(destination));
  };
  return <div className="workspace-shell">
    <a className="skip-to-content" href="#workspace-content">Към съдържанието</a>
    <aside className="workspace-sidebar" onKeyDown={(event) => {
      if (event.key === "Escape" && menuOpen) { closeMenu(); toggleRef.current?.focus(); }
    }}>
      <div className="workspace-brand-row">
        <Link className="brand" href="/" onClick={closeMenu} aria-label="onFlows начало"><Image src="/brand/onflows-mark.png" width={33} height={40} alt="onFlows лого" priority /><span>onFlows</span></Link>
        <div className="workspace-header-actions">
        <Link className="workspace-inbox-link" href="/notifications" prefetch={false} aria-label="Известия" title="Известия" aria-current={pathname === "/notifications" ? "page" : undefined} onClick={closeMenu}><NavIcon name="bell" /></Link>
        <button ref={toggleRef} className="menu-toggle" type="button" aria-expanded={menuOpen} aria-controls="workspace-navigation" onClick={() => setMenuOpen(!menuOpen)}>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">{menuOpen ? <path d="m6 6 12 12M6 18 18 6" /> : <path d="M4 6h16M4 12h16M4 18h16" />}</svg><span>{menuOpen ? "Затвори" : "Меню"}</span>
        </button>
        </div>
      </div>
      <div id="workspace-navigation" className={`workspace-navigation${menuOpen ? " is-open" : ""}`}>
        <p className="workspace-label">Тренировъчен дневник</p>
        <nav className="workspace-links" aria-label="Основна навигация">
          {sections.map(({ href, label, icon }) => <Link key={href} href={href} prefetch={false} className={href === "/assistant" ? "workspace-assistant-link" : undefined} aria-current={pathname === href || (href !== "/" && href !== "/management" && pathname.startsWith(`${href}/`)) ? "page" : undefined} onNavigate={(event) => navigate(href, label, event)}><NavIcon name={icon} /><span>{label}</span></Link>)}
        </nav>
        <div className="workspace-athlete" onClick={(event) => { if ((event.target as HTMLElement).closest("a")) closeMenu(); }}>{athlete}</div>
        <div className="workspace-tools"><Link href="/account" prefetch={false} onClick={closeMenu} aria-current={pathname === "/account" ? "page" : undefined}>Акаунт и спортисти</Link><ThemeToggle /></div>
        <InstallApp compact />
      </div>
    </aside>
    {menuOpen && <button className="workspace-menu-backdrop" type="button" aria-label="Затвори навигацията" onClick={() => { closeMenu(); toggleRef.current?.focus(); }} />}
    <div id="workspace-content" className="workspace-content" tabIndex={-1} aria-busy={pending}>
      {pending && <div className="workspace-navigation-progress" role="status">Зареждаме „{destinationLabel}“…</div>}
      <NutritionReminder key={pathname} />
      {children}
    </div>
    <nav className="mobile-navigation" aria-label="Бърза навигация">
      {sections.filter(section => ["/", "/assistant", "/activities", "/trainability", "/management"].includes(section.href)).map(({href,label,icon}) => <Link key={href} href={href} prefetch={false} className={href === "/assistant" ? "workspace-assistant-link" : undefined} aria-current={pathname === href || (href !== "/" && pathname.startsWith(`${href}/`)) ? "page" : undefined} onNavigate={event => navigate(href,label,event)}><NavIcon name={icon} /><span>{mobileLabels[href]}</span></Link>)}
    </nav>
  </div>;
}
