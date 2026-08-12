import type { Metadata } from 'next';

import { Masthead } from '@/components/shell/Masthead';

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

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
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
