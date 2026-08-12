import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { GuardrailLog } from '@/components/governance/GuardrailLog';
import type { GuardrailDecision } from '@/lib/api/governance';

function decision(overrides: Partial<GuardrailDecision> = {}): GuardrailDecision {
  return {
    id: 'decision-1',
    agentId: 'agent-1',
    runId: 'run-1',
    stage: 'egress',
    decision: 'redact',
    rule: 'aws_access_key_id',
    reason: 'Redacted 1 match(es) before the output left the platform.',
    subject: 'output',
    matchCount: 1,
    contentHash: 'abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789',
    policySnapshot: {},
    correlationId: 'corr-1',
    createdAt: '2026-01-01T00:00:00Z',
    ...overrides,
  } as GuardrailDecision;
}

describe('GuardrailLog', () => {
  it('says an empty log means everything passed, not that nothing was checked', () => {
    render(<GuardrailLog decisions={[]} />);

    expect(screen.getByText(/every turn passed its checks/)).toBeInTheDocument();
  });

  it('names the stage and the rule that fired', () => {
    render(<GuardrailLog decisions={[decision()]} />);

    expect(screen.getByText('egress · aws_access_key_id')).toBeInTheDocument();
    expect(screen.getByText('redact')).toBeInTheDocument();
  });

  it('shows a truncated hash rather than the content that fired the rule', () => {
    render(<GuardrailLog decisions={[decision()]} />);

    expect(screen.getByText(/sha256:abcdef012345/)).toBeInTheDocument();
  });

  it('renders a block with its own tone', () => {
    render(
      <GuardrailLog
        decisions={[decision({ decision: 'block', stage: 'ingress', rule: 'max_input_chars' })]}
      />,
    );

    expect(screen.getByText('block')).toBeInTheDocument();
    expect(screen.getByText('ingress · max_input_chars')).toBeInTheDocument();
  });

  it('pluralises the match count correctly', () => {
    render(<GuardrailLog decisions={[decision({ matchCount: 3 })]} />);

    expect(screen.getByText(/3 matches/)).toBeInTheDocument();
  });
});
