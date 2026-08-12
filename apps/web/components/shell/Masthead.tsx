import Link from 'next/link';

import { DemoModeToggle } from '@/components/shell/DemoModeToggle';

const NAV_ITEMS = [
  { href: '/', label: 'Dashboard' },
  { href: '/agents', label: 'Agents' },
  { href: '/workflows', label: 'Workflows' },
  { href: '/runs', label: 'Runs' },
  { href: '/channels', label: 'Channels' },
  { href: '/messages', label: 'Messages' },
  { href: '/governance', label: 'Governance' },
];

export function Masthead() {
  return (
    <header className="masthead">
      <Link className="wordmark" href="/">
        <span className="mark">Yuno</span>
        <span>Agent Orchestration</span>
      </Link>
      <nav className="nav" aria-label="Primary">
        {NAV_ITEMS.map((item) => (
          <Link key={item.href} href={item.href}>
            {item.label}
          </Link>
        ))}
        <DemoModeToggle />
      </nav>
    </header>
  );
}
