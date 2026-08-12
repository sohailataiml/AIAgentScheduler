import type { Metadata } from 'next';

import { Masthead } from '@/components/shell/Masthead';
import { RUNTIME_API_BASE_URL_KEY, publicApiBaseUrl } from '@/lib/api/config';

import './globals.css';
import './console.css';
import './workflow.css';

export const metadata: Metadata = {
  title: {
    default: 'Yuno — Agent Orchestration',
    template: '%s · Yuno',
  },
  description:
    'Yuno orchestrates persistent AI agents: workflows, durable runs, memory, schedules, guardrails, and delivery.',
};

// The public API origin is read per request, so one built image serves any
// environment. Rendering it statically would bake in whatever was set at build
// time - which on a hosting platform is before the API's URL even exists.
export const dynamic = 'force-dynamic';

export default function RootLayout({ children }: { children: React.ReactNode }) {
  // Handed to the browser rather than baked into the bundle. JSON-encoded so a
  // value containing a quote cannot break out of the script element.
  const runtimeApiBaseUrl = `window[${JSON.stringify(RUNTIME_API_BASE_URL_KEY)}]=${JSON.stringify(
    publicApiBaseUrl(),
  )};`;

  return (
    <html lang="en">
      <body>
        <script
          // Must run before any client component reads the origin, so it goes
          // first in the body rather than in an effect.
          dangerouslySetInnerHTML={{ __html: runtimeApiBaseUrl }}
        />
        <a className="skip-link" href="#main">
          Skip to main content
        </a>
        <div className="shell">
          <Masthead />
          <main id="main">{children}</main>
          <footer className="footer">
            <span>Yuno control plane · PostgreSQL is the source of truth</span>
            <span>Agent execution runs behind the AgentRuntime port</span>
          </footer>
        </div>
      </body>
    </html>
  );
}
