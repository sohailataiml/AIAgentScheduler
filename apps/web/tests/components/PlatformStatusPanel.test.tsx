import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { PlatformStatusPanel } from '@/components/status/PlatformStatusPanel';
import { StatusPill, toneForStatus } from '@/components/status/StatusPill';
import type { PlatformStatus } from '@/lib/api/health';

const READY: PlatformStatus = {
  kind: 'reachable',
  readiness: {
    status: 'ready',
    components: [
      { name: 'database', status: 'ok', data: {} },
      { name: 'redis', status: 'ok', data: {} },
      { name: 'migrations', status: 'ok', data: { applied: ['0001_initial'] } },
      { name: 'runtime', status: 'ok', detail: 'deterministic in-process runtime', data: {} },
    ],
  },
};

describe('PlatformStatusPanel', () => {
  it('lists every reported component', () => {
    render(<PlatformStatusPanel status={READY} />);

    const items = screen.getAllByRole('listitem');
    expect(items).toHaveLength(4);
    expect(within(items[0]!).getByRole('heading', { name: 'database' })).toBeInTheDocument();
  });

  it('renders structured component data', () => {
    render(<PlatformStatusPanel status={READY} />);

    expect(screen.getByText('applied=0001_initial')).toBeInTheDocument();
  });

  it('shows a degraded runtime without marking the platform not ready', () => {
    const degraded: PlatformStatus = {
      kind: 'reachable',
      readiness: {
        status: 'ready',
        components: [{ name: 'runtime', status: 'degraded', detail: 'runtime_unavailable' }],
      },
    };

    render(<PlatformStatusPanel status={degraded} />);

    expect(screen.getByText('ready')).toBeInTheDocument();
    expect(screen.getByText('degraded')).toBeInTheDocument();
  });

  it('gives actionable recovery steps when the API is unreachable', () => {
    render(
      <PlatformStatusPanel
        status={{ kind: 'unreachable', code: 'network_error', message: 'Could not reach API.' }}
      />,
    );

    expect(screen.getByText('API unreachable')).toBeInTheDocument();
    expect(screen.getByText('Could not reach API.')).toBeInTheDocument();
    expect(screen.getAllByRole('listitem').length).toBeGreaterThan(0);
  });
});

describe('StatusPill', () => {
  it.each([
    ['ok', 'ok'],
    ['ready', 'ok'],
    ['degraded', 'warn'],
    ['error', 'bad'],
    ['not_ready', 'bad'],
    ['something-new', 'warn'],
  ])('maps %s to the %s tone', (status, tone) => {
    expect(toneForStatus(status)).toBe(tone);
  });

  it('exposes the raw status for assistive technology and styling hooks', () => {
    render(<StatusPill status="not_ready" />);

    const pill = screen.getByText('not ready');
    expect(pill).toHaveAttribute('data-status', 'not_ready');
    expect(pill).toHaveAttribute('data-tone', 'bad');
  });
});
