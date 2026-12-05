import "./globals.css";

import type { Metadata } from "next";

import { AppShell } from "@/components/AppShell";
import { getPrincipal } from "@/lib/api";
import type { Principal } from "@/lib/types";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: {
    default: "ACP Console",
    template: "%s · ACP Console",
  },
  description: "Run timeline, approval queue and cost view for Agent Control Plane.",
};

export default async function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  let principal: Principal | null = null;
  try {
    principal = await getPrincipal();
  } catch {
    // The shell still renders; each page surfaces the actual API or configuration error.
  }

  return (
    <html lang="en">
      <body>
        <AppShell principal={principal}>{children}</AppShell>
      </body>
    </html>
  );
}
