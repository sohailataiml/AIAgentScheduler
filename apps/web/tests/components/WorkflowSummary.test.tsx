import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { WorkflowSummary } from '@/components/workflows/WorkflowSummary';
import type { WorkflowDefinition } from '@/lib/api/workflows';

const DEFINITION = {
  schemaVersion: 1,
  nodes: [
    { id: 'start', type: 'trigger', label: 'Request', position: { x: 0, y: 0 }, config: {} },
    { id: 'writer', type: 'agent', label: 'Writer', position: { x: 0, y: 0 }, config: {} },
    { id: 'done', type: 'end', label: 'Done', position: { x: 0, y: 0 }, config: {} },
  ],
  edges: [
    { id: 'e1', source: 'start', target: 'writer', label: '', condition: { type: 'always' } },
    {
      id: 'e2',
      source: 'writer',
      target: 'done',
      label: 'approved',
      condition: { type: 'otherwise' },
    },
  ],
  limits: { maxNodeExecutions: 20, maxRunSeconds: 300 },
} as unknown as WorkflowDefinition;

describe('WorkflowSummary', () => {
  it('lists the graph as text alongside the canvas', () => {
    render(<WorkflowSummary definition={DEFINITION} />);

    expect(screen.getByText('start')).toBeInTheDocument();
    expect(screen.getByText('writer')).toBeInTheDocument();
    expect(screen.getByText('start → writer')).toBeInTheDocument();
  });

  it('reports how many issues each element has', () => {
    render(
      <WorkflowSummary
        definition={DEFINITION}
        issues={[
          { code: 'orphan_node', message: 'No inbound edge.', severity: 'error', nodeId: 'writer' },
        ]}
      />,
    );

    expect(screen.getByText(/1 issue\(s\)/)).toBeInTheDocument();
  });

  it('lets a keyboard user select a node', async () => {
    const onSelectNode = vi.fn();
    render(<WorkflowSummary definition={DEFINITION} onSelectNode={onSelectNode} />);

    await userEvent.click(screen.getByRole('button', { name: /writer/i }));

    expect(onSelectNode).toHaveBeenCalledWith('writer');
  });

  it('lets a keyboard user select an edge', async () => {
    const onSelectEdge = vi.fn();
    render(<WorkflowSummary definition={DEFINITION} onSelectEdge={onSelectEdge} />);

    await userEvent.click(screen.getByRole('button', { name: /start → writer/ }));

    expect(onSelectEdge).toHaveBeenCalledWith('e1');
  });

  it('says so when the graph is empty', () => {
    render(
      <WorkflowSummary
        definition={{ schemaVersion: 1, nodes: [], edges: [] } as unknown as WorkflowDefinition}
      />,
    );

    expect(screen.getByText(/no nodes yet/i)).toBeInTheDocument();
  });
});
