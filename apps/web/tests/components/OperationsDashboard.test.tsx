import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { OperationsDashboard } from '@/components/operations/OperationsDashboard';
import { TemplateGallery } from '@/components/workflows/TemplateGallery';
import type { OperationsSnapshot } from '@/lib/api/operations';
import type { WorkflowTemplate } from '@/lib/api/templates';

class StubEventSource {
  static instances: StubEventSource[] = [];
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onmessage: (() => void) | null = null;
  readonly listeners = new Set<string>();

  constructor(readonly url: string) {
    StubEventSource.instances.push(this);
  }

  addEventListener(type: string) {
    this.listeners.add(type);
  }
  removeEventListener(type: string) {
    this.listeners.delete(type);
  }
  close() {}
}

vi.stubGlobal('EventSource', StubEventSource);
vi.mock('next/navigation', () => ({ useRouter: () => ({ refresh: vi.fn() }) }));

function snapshot(overrides: Partial<OperationsSnapshot> = {}): OperationsSnapshot {
  return {
    generatedAt: '2026-08-11T00:00:00Z',
    runsByStatus: { running: 2, succeeded: 40 },
    activeRuns: [],
    nodesRunning: 1,
    nodesQueued: 3,
    nodesRetrying: 0,
    messagesPending: 0,
    outboxByStatus: {},
    deadLetters: 0,
    channelOutputsByStatus: {},
    channelUpdatesRecent: 0,
    channelUpdatesRejected: 0,
    schedulesEnabled: 0,
    upcoming: [],
    agentsActive: 2,
    memories: 4,
    guardrailDenials: 0,
    guardrailRedactions: 0,
    runsRecent: 12,
    runsFailedRecent: 0,
    inputTokensRecent: 1234,
    outputTokensRecent: 567,
    toolCallsRecent: 3,
    avgNodeLatencyMs: 42,
    queues: [
      { name: 'yuno:jobs', depth: 0, oldestAgeSeconds: 0, available: true },
      { name: 'yuno:cron', depth: 0, oldestAgeSeconds: 0, available: true },
    ],
    workers: [
      { name: 'worker', alive: true, detail: '' },
      { name: 'scheduler', alive: true, detail: '' },
    ],
    ...overrides,
  } as OperationsSnapshot;
}

beforeEach(() => {
  StubEventSource.instances = [];
});

describe('OperationsDashboard', () => {
  it('shows the counts that matter right now', () => {
    render(<OperationsDashboard initial={snapshot()} />);

    expect(screen.getByTestId('metric-running')).toHaveTextContent('2');
  });

  it('subscribes from the end of the log rather than replaying it', () => {
    // Without `tail` the dashboard would replay every event ever written just
    // to learn that something changed.
    render(<OperationsDashboard initial={snapshot()} />);

    expect(StubEventSource.instances[0]?.url).toContain('tail=true');
  });

  it('subscribes to named event types, not just onmessage', () => {
    // Every SSE frame carries `event: <type>`, so a listener-free stream never
    // fires at all.
    render(<OperationsDashboard initial={snapshot()} />);

    expect(StubEventSource.instances[0]?.listeners.has('run.succeeded')).toBe(true);
    expect(StubEventSource.instances[0]?.listeners.has('channel.output_sent')).toBe(true);
  });

  it('reports an unreadable queue as unknown rather than zero', () => {
    // Zero and "I could not read Redis" look identical as a number and mean
    // opposite things.
    render(
      <OperationsDashboard
        initial={snapshot({
          queues: [{ name: 'yuno:jobs', depth: 0, oldestAgeSeconds: 0, available: false }],
        })}
      />,
    );

    expect(screen.getByTestId('ops-infra')).toHaveTextContent('unknown');
  });

  it('marks a dead worker rather than quietly showing nothing', () => {
    render(
      <OperationsDashboard
        initial={snapshot({
          workers: [
            { name: 'worker', alive: false, detail: 'no heartbeat in the last 15 seconds' },
          ],
        })}
      />,
    );

    const worker = screen.getByTestId('worker-worker');
    expect(worker).toHaveTextContent('down');
    expect(worker).toHaveAttribute('data-tone', 'error');
  });

  it('escalates dead letters visually as well as numerically', () => {
    render(<OperationsDashboard initial={snapshot({ deadLetters: 3 })} />);

    expect(screen.getByTestId('metric-dead-letters')).toHaveAttribute('data-tone', 'error');
  });

  it('shows the node a run is sitting on', () => {
    render(
      <OperationsDashboard
        initial={snapshot({
          activeRuns: [
            {
              runId: 'run-1234abcd',
              workflowId: 'w1',
              status: 'running',
              triggerType: 'telegram',
              correlationId: 'c1',
              currentNode: 'writer',
              currentNodeStatus: 'running',
              agentName: 'Writer',
              startedAt: null,
              createdAt: '2026-08-11T00:00:00Z',
            },
          ],
        })}
      />,
    );

    expect(screen.getByTestId('active-runs')).toHaveTextContent('at writer');
    expect(screen.getByRole('link', { name: /Open run/ })).toHaveAttribute(
      'href',
      '/runs/run-1234abcd',
    );
  });

  it('says nothing is running instead of showing an empty list', () => {
    render(<OperationsDashboard initial={snapshot()} />);

    expect(screen.getByText(/Nothing running/)).toBeInTheDocument();
  });
});

describe('TemplateGallery', () => {
  function template(overrides: Partial<WorkflowTemplate> = {}): WorkflowTemplate {
    return {
      slug: 'research-pipeline',
      name: 'Research Pipeline',
      summary: 'Research, write, and review.',
      description: 'A longer description.',
      category: 'research',
      highlights: ['A bounded revision loop'],
      agentSlugs: ['research-analyst', 'technical-writer'],
      nodeCount: 7,
      installed: false,
      published: false,
      workflowId: null,
      agentsToCreate: ['research-analyst', 'technical-writer'],
      ...overrides,
    } as WorkflowTemplate;
  }

  it('says which agents it will create before anything is installed', () => {
    render(<TemplateGallery templates={[template()]} />);

    expect(screen.getByTestId('template-gallery')).toHaveTextContent(
      'will create research-analyst, technical-writer',
    );
  });

  it('promises to reuse agents that already exist', () => {
    // Quietly overwriting a tuned persona would be the worst possible surprise.
    render(<TemplateGallery templates={[template({ agentsToCreate: [] })]} />);

    expect(screen.getByTestId('template-gallery')).toHaveTextContent('reused');
  });

  it('offers to open a template that is already published', () => {
    render(
      <TemplateGallery
        templates={[template({ installed: true, published: true, workflowId: 'w1' })]}
      />,
    );

    expect(screen.getByRole('link', { name: 'Open' })).toHaveAttribute('href', '/workflows/w1');
    expect(screen.getByTestId('install-research-pipeline')).toHaveTextContent('Reinstall');
  });
});
