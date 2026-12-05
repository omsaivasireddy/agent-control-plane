"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const LINKS = [
  { href: "/", label: "Overview" },
  { href: "/runs", label: "Runs" },
  { href: "/approvals", label: "Approvals" },
  { href: "/usage", label: "Usage & cost" },
];

function isActive(pathname: string, href: string): boolean {
  return href === "/" ? pathname === "/" : pathname.startsWith(href);
}

export function NavLinks() {
  const pathname = usePathname();
  return (
    <nav className="nav" aria-label="Console sections">
      {LINKS.map((link) => (
        <Link
          key={link.href}
          href={link.href}
          className={`nav__link ${isActive(pathname, link.href) ? "nav__link--active" : ""}`}
        >
          <span className="nav__marker" aria-hidden="true" />
          {link.label}
        </Link>
      ))}
    </nav>
  );
}
