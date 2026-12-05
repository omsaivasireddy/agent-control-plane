import { consoleTitle } from "@/lib/config";
import { shortId } from "@/lib/format";
import type { Principal } from "@/lib/types";
import { NavLinks } from "./NavLinks";
import type { ReactNode } from "react";

export function AppShell({
  principal,
  children,
}: {
  principal: Principal | null;
  children: ReactNode;
}) {
  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand__logo" aria-hidden="true">
            ACP
          </div>
          <div>
            <div className="brand__name">{consoleTitle()}</div>
            <div className="brand__sub">Console</div>
          </div>
        </div>

        <NavLinks />

        <div className="sidebar__foot">
          {principal ? (
            <>
              <div className="conn conn--ok">
                <span className="conn__dot" aria-hidden="true" />
                API connected
              </div>
              <div className="meta">
                tenant <code>{shortId(principal.tenant_id)}</code>
              </div>
              <div className="meta">
                <span className={`role role--${principal.role}`}>{principal.role}</span>
                <span className="meta__sep">via {principal.auth_method}</span>
              </div>
            </>
          ) : (
            <>
              <div className="conn conn--down">
                <span className="conn__dot" aria-hidden="true" />
                API not reachable
              </div>
              <div className="meta">Check ACP_API_URL and ACP_API_KEY.</div>
            </>
          )}
        </div>
      </aside>

      <main className="main">
        <header className="topbar">
          <span>Governed tool calls, runs and spend</span>
          <span className="topbar__hint">Times shown in UTC</span>
        </header>
        <div className="content">{children}</div>
      </main>
    </div>
  );
}
