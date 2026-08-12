import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { AgentList } from '@/components/agents/AgentList';
import type { Agent } from '@/lib/api/agents';

function agent(overrides: Partial<Agent> = {}): Agent {
  return {
    id: 'agent-1',
    workspaceId: 'workspace-1',
    slug: 'researcher',
    name: 'Researcher',
    description: 'Finds concise, sourced facts.',
    status: 'active',
    runtimeType: 'openclaw',
    persona: { personaPrompt: 'Be concise.', model: 'default', temperature: 0.2 },
    runtime: { timeoutSeconds: 120, maxAttempts: 3 },
    tools: { allowed: ['safe_search'] },
    memory: { enabled: true, maxItems: 10 },
    guardrails: { maxOutputChars: 20000 },
    version: 1,
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-01T00:00:00Z',
    ...overrides,
  } as Agent;
}

describe('AgentList', () => {
  it('offers a way forward when there are no agents', () => {
    render(<AgentList agents={[]} />);

    expect(screen.getByRole('heading', { name: 'No agents yet' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Create an agent' })).toHaveAttribute(
      'href',
      '/agents/new',
    );
  });

  it('links each agent to its detail page', () => {
    render(<AgentList agents={[agent()]} />);

    expect(screen.getByRole('link', { name: 'Researcher' })).toHaveAttribute(
      'href',
      '/agents/agent-1',
    );
  });

  it('surfaces the configuration that governs a turn', () => {
    render(<AgentList agents={[agent()]} />);

    expect(screen.getByText('safe_search')).toBeInTheDocument();
    expect(screen.getByText('10 items')).toBeInTheDocument();
    expect(screen.getByText('default')).toBeInTheDocument();
  });

  it('shows when an agent has no tools rather than leaving it blank', () => {
    const base = agent();
    render(<AgentList agents={[agent({ tools: { ...base.tools, allowed: [] } })]} />);

    expect(screen.getByText('none')).toBeInTheDocument();
  });

  it('reports memory being switched off', () => {
    const base = agent();
    render(<AgentList agents={[agent({ memory: { ...base.memory, enabled: false } })]} />);

    expect(screen.getByText('off')).toBeInTheDocument();
  });

  it('labels a disabled agent by text, not only colour', () => {
    render(<AgentList agents={[agent({ status: 'disabled' })]} />);

    expect(screen.getByText('disabled')).toBeInTheDocument();
  });
});
