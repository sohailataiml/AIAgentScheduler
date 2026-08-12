import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { ScheduleBoard } from '@/components/governance/ScheduleBoard';
import type { ScheduleOccurrence, ScheduleRead } from '@/lib/api/governance';

function schedule(overrides: Partial<ScheduleRead> = {}): ScheduleRead {
  return {
    id: 'schedule-1',
    agentId: 'agent-1',
    kind: 'cron',
    cron: '0 9 * * 1-5',
    timezone: 'UTC',
    inputTemplate: {},
    enabled: true,
    misfirePolicy: 'fire_once',
    nextFireAt: '2026-01-02T09:00:00Z',
    lastFireAt: null,
    fireCount: 0,
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-01T00:00:00Z',
    ...overrides,
  } as ScheduleRead;
}

function occurrence(overrides: Partial<ScheduleOccurrence> = {}): ScheduleOccurrence {
  return {
    id: 'occurrence-1',
    scheduleId: 'schedule-1',
    scheduledFor: '2026-01-02T09:00:00Z',
    status: 'started',
    attempt: 1,
    createdAt: '2026-01-02T09:00:01Z',
    ...overrides,
  } as ScheduleOccurrence;
}

describe('ScheduleBoard', () => {
  it('describes a cron schedule by its expression and zone', () => {
    render(<ScheduleBoard schedules={[schedule()]} occurrences={[]} />);

    expect(screen.getByText('0 9 * * 1-5 (UTC)')).toBeInTheDocument();
  });

  it('describes an interval schedule by its period', () => {
    render(
      <ScheduleBoard
        schedules={[schedule({ kind: 'interval', cron: '', intervalSeconds: 300 })]}
        occurrences={[]}
      />,
    );

    expect(screen.getByText('every 300s')).toBeInTheDocument();
  });

  it('describes a one-shot schedule by its moment', () => {
    render(
      <ScheduleBoard
        schedules={[schedule({ kind: 'one_shot', cron: '', runAt: '2026-06-01T12:00:00Z' })]}
        occurrences={[]}
      />,
    );

    expect(screen.getByText(/once at/)).toBeInTheDocument();
  });

  it('says a disabled schedule has no cursor rather than showing nothing', () => {
    render(
      <ScheduleBoard
        schedules={[schedule({ enabled: false, nextFireAt: null })]}
        occurrences={[]}
      />,
    );

    expect(screen.getByText(/no cursor/)).toBeInTheDocument();
    expect(screen.getByText('disabled')).toBeInTheDocument();
  });

  it('shows a skipped firing and why, so a missed window is explainable', () => {
    render(
      <ScheduleBoard
        schedules={[schedule()]}
        occurrences={[occurrence({ status: 'skipped', errorMessage: 'misfire' })]}
      />,
    );

    expect(screen.getByText('skipped')).toBeInTheDocument();
    expect(screen.getByText(/misfire/)).toBeInTheDocument();
  });

  it('survives an occurrence whose schedule has been deleted', () => {
    render(<ScheduleBoard schedules={[]} occurrences={[occurrence()]} />);

    expect(screen.getByText('deleted schedule')).toBeInTheDocument();
  });

  it('explains both empty states', () => {
    render(<ScheduleBoard schedules={[]} occurrences={[]} />);

    expect(screen.getByText(/No schedules yet/)).toBeInTheDocument();
    expect(screen.getByText(/Nothing has fired yet/)).toBeInTheDocument();
  });
});
