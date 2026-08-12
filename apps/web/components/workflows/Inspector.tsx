'use client';

import type { Agent } from '@/lib/api/agents';
import type { ValidationIssue, WorkflowDefinition, WorkflowEdge } from '@/lib/api/workflows';
import { NODE_TYPE_LABELS, issuesFor } from '@/lib/workflow/graph';

type Condition = NonNullable<WorkflowEdge['condition']>;

interface Props {
  definition: WorkflowDefinition;
  issues: ValidationIssue[];
  agents: Agent[];
  selectedNodeId: string | null;
  selectedEdgeId: string | null;
  onUpdateNode: (
    nodeId: string,
    changes: { label?: string; config?: Record<string, unknown> },
  ) => void;
  onUpdateEdge: (edgeId: string, changes: Partial<WorkflowEdge>) => void;
  onDeleteNode: (nodeId: string) => void;
  onDeleteEdge: (edgeId: string) => void;
  onUpdateLimits: (limits: { maxNodeExecutions: number; maxRunSeconds: number }) => void;
}

const OPERATORS = [
  'eq',
  'ne',
  'gt',
  'gte',
  'lt',
  'lte',
  'contains',
  'not_contains',
  'matches',
  'exists',
  'not_exists',
] as const;

/** Edits whatever is selected: a node, an edge, or the workflow's own limits. */
export function Inspector(props: Props) {
  const { definition, issues, selectedNodeId, selectedEdgeId } = props;

  const node = selectedNodeId
    ? (definition.nodes ?? []).find((candidate) => candidate.id === selectedNodeId)
    : undefined;
  const edge = selectedEdgeId
    ? (definition.edges ?? []).find((candidate) => candidate.id === selectedEdgeId)
    : undefined;

  if (node) {
    return <NodeInspector {...props} node={node} issues={issuesFor(issues, { nodeId: node.id })} />;
  }
  if (edge) {
    return <EdgeInspector {...props} edge={edge} issues={issuesFor(issues, { edgeId: edge.id })} />;
  }
  return <LimitsInspector {...props} />;
}

function NodeInspector({
  node,
  issues,
  agents,
  definition,
  onUpdateNode,
  onDeleteNode,
}: Props & { node: NonNullable<WorkflowDefinition['nodes']>[number]; issues: ValidationIssue[] }) {
  const config = (node.config ?? {}) as Record<string, unknown>;
  const update = (changes: Record<string, unknown>) =>
    onUpdateNode(node.id, { config: { ...config, ...changes } });

  return (
    <div className="inspector">
      <header className="inspector-head">
        <span className="tag">{NODE_TYPE_LABELS[node.type] ?? node.type}</span>
        <code className="inspector-id">{node.id}</code>
      </header>

      <IssueList issues={issues} />

      <label className="field">
        <span className="field-label">Label</span>
        <input
          value={node.label ?? ''}
          onChange={(event) => onUpdateNode(node.id, { label: event.target.value })}
        />
      </label>

      {node.type === 'agent' ? (
        <>
          <label className="field">
            <span className="field-label">Agent</span>
            <select
              data-testid="agent-select"
              value={String(config.agentId ?? '')}
              onChange={(event) => update({ agentId: event.target.value })}
            >
              <option value="">Select an agent…</option>
              {agents.map((agent) => (
                <option key={agent.id} value={agent.id} disabled={agent.status !== 'active'}>
                  {agent.name}
                  {agent.status !== 'active' ? ` (${agent.status})` : ''}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span className="field-label">Input template</span>
            <span className="field-hint">
              {'{input}'} is the run input; {'{nodeId}'} is that node’s output. Empty means: use
              whatever the previous node produced.
            </span>
            <textarea
              rows={3}
              value={String(config.inputTemplate ?? '')}
              onChange={(event) => update({ inputTemplate: event.target.value })}
            />
          </label>
          <div className="field-row">
            <label className="field">
              <span className="field-label">Timeout (s)</span>
              <input
                type="number"
                min={5}
                max={900}
                value={String(config.timeoutSeconds ?? '')}
                placeholder="agent default"
                onChange={(event) =>
                  update({
                    timeoutSeconds: event.target.value ? Number(event.target.value) : null,
                  })
                }
              />
            </label>
            <label className="field">
              <span className="field-label">Max attempts</span>
              <input
                type="number"
                min={1}
                max={10}
                value={String(config.maxAttempts ?? '')}
                placeholder="agent default"
                onChange={(event) =>
                  update({ maxAttempts: event.target.value ? Number(event.target.value) : null })
                }
              />
            </label>
          </div>
          <label className="field">
            <span className="field-label">On failure</span>
            <select
              value={String(config.onFailure ?? 'fail_run')}
              onChange={(event) => update({ onFailure: event.target.value })}
            >
              <option value="fail_run">Fail the run</option>
              <option value="continue">Continue without this branch</option>
            </select>
          </label>
        </>
      ) : null}

      {node.type === 'router' ? (
        <label className="field">
          <span className="field-label">Matching</span>
          <span className="field-hint">
            Conditions live on this node’s outgoing edges. Select an edge to edit one.
          </span>
          <select
            value={String(config.mode ?? 'first_match')}
            onChange={(event) => update({ mode: event.target.value })}
          >
            <option value="first_match">Take the first match</option>
            <option value="all_matches">Take every match</option>
          </select>
        </label>
      ) : null}

      {node.type === 'merge' ? (
        <p className="field-hint">
          Waits for every inbound branch that can still arrive, then combines their outputs by
          source node. Inbound:{' '}
          {(definition.edges ?? [])
            .filter((candidate) => candidate.target === node.id)
            .map((candidate) => candidate.source)
            .join(', ') || 'none yet'}
          .
        </p>
      ) : null}

      {node.type === 'telegram_output' ? (
        <>
          <label className="field">
            <span className="field-label">Chat</span>
            <select
              value={String(config.chatSource ?? 'trigger')}
              onChange={(event) => update({ chatSource: event.target.value })}
            >
              <option value="trigger">The chat that started the run</option>
              <option value="static">A fixed chat id</option>
            </select>
          </label>
          {config.chatSource === 'static' ? (
            <label className="field">
              <span className="field-label">Chat id</span>
              <input
                value={String(config.chatId ?? '')}
                onChange={(event) => update({ chatId: event.target.value })}
              />
            </label>
          ) : null}
          <p className="field-hint">
            Milestone 2 records the outbound message durably; sending it is the Telegram milestone.
          </p>
        </>
      ) : null}

      {node.type !== 'trigger' ? (
        <button type="button" className="button subtle" onClick={() => onDeleteNode(node.id)}>
          Delete node
        </button>
      ) : (
        <p className="field-hint">The trigger is the entry point and cannot be removed.</p>
      )}
    </div>
  );
}

function EdgeInspector({
  edge,
  issues,
  onUpdateEdge,
  onDeleteEdge,
}: Props & { edge: WorkflowEdge; issues: ValidationIssue[] }) {
  const condition = (edge.condition ?? { type: 'always' }) as Condition;

  const setCondition = (next: Condition) => onUpdateEdge(edge.id, { condition: next });

  return (
    <div className="inspector">
      <header className="inspector-head">
        <span className="tag">Edge</span>
        <code className="inspector-id">
          {edge.source} → {edge.target}
        </code>
      </header>

      <IssueList issues={issues} />

      <label className="field">
        <span className="field-label">Label</span>
        <input
          value={edge.label ?? ''}
          onChange={(event) => onUpdateEdge(edge.id, { label: event.target.value })}
        />
      </label>

      <label className="field">
        <span className="field-label">Condition</span>
        <select
          value={condition.type}
          onChange={(event) => {
            const type = event.target.value;
            if (type === 'expression') {
              setCondition({
                type: 'expression',
                path: '$.output.data.decision',
                operator: 'eq',
                value: 'reject',
              } as Condition);
            } else {
              setCondition({ type } as Condition);
            }
          }}
        >
          <option value="always">Always</option>
          <option value="expression">When a value matches</option>
          <option value="otherwise">Otherwise (router default)</option>
        </select>
      </label>

      {condition.type === 'expression' ? (
        <>
          <label className="field">
            <span className="field-label">Path</span>
            <span className="field-hint">
              A path into the source node’s result, for example <code>$.output.data.decision</code>.
            </span>
            <input
              value={condition.path}
              onChange={(event) => setCondition({ ...condition, path: event.target.value })}
            />
          </label>
          <div className="field-row">
            <label className="field">
              <span className="field-label">Operator</span>
              <select
                value={condition.operator ?? 'eq'}
                onChange={(event) =>
                  setCondition({ ...condition, operator: event.target.value } as Condition)
                }
              >
                {OPERATORS.map((operator) => (
                  <option key={operator} value={operator}>
                    {operator}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span className="field-label">Value</span>
              <input
                value={String(condition.value ?? '')}
                onChange={(event) =>
                  setCondition({ ...condition, value: event.target.value } as Condition)
                }
                disabled={condition.operator === 'exists' || condition.operator === 'not_exists'}
              />
            </label>
          </div>
        </>
      ) : null}

      <label className="field">
        <span className="field-label">Feedback loop</span>
        <span className="field-hint">
          Mark this edge as a bounded feedback edge so it may point back to an earlier node. Every
          cycle needs one, and it may not be unconditional.
        </span>
        <div className="checkbox">
          <input
            id={`loop-${edge.id}`}
            type="checkbox"
            checked={Boolean(edge.loop)}
            onChange={(event) =>
              onUpdateEdge(edge.id, {
                loop: event.target.checked ? { maxIterations: 3 } : null,
              } as Partial<WorkflowEdge>)
            }
          />
          <label htmlFor={`loop-${edge.id}`}>Bounded feedback edge</label>
        </div>
      </label>

      {edge.loop ? (
        <label className="field">
          <span className="field-label">Max iterations</span>
          <input
            type="number"
            min={1}
            max={10}
            value={edge.loop.maxIterations}
            onChange={(event) =>
              onUpdateEdge(edge.id, {
                loop: { maxIterations: Number(event.target.value) },
              } as Partial<WorkflowEdge>)
            }
          />
        </label>
      ) : null}

      <button type="button" className="button subtle" onClick={() => onDeleteEdge(edge.id)}>
        Delete edge
      </button>
    </div>
  );
}

function LimitsInspector({ definition, issues, onUpdateLimits }: Props) {
  const limits = definition.limits ?? { maxNodeExecutions: 50, maxRunSeconds: 900 };
  const graphIssues = issues.filter((issue) => !issue.nodeId && !issue.edgeId);

  return (
    <div className="inspector">
      <header className="inspector-head">
        <span className="tag">Workflow</span>
      </header>

      <IssueList issues={graphIssues} />

      <p className="field-hint">Select a node or an edge to configure it.</p>

      <label className="field">
        <span className="field-label">Max node executions</span>
        <span className="field-hint">
          Global safety bound. A run that would exceed it fails instead of spinning.
        </span>
        <input
          type="number"
          min={1}
          max={500}
          value={limits.maxNodeExecutions}
          onChange={(event) =>
            onUpdateLimits({
              maxNodeExecutions: Number(event.target.value),
              maxRunSeconds: limits.maxRunSeconds,
            })
          }
        />
      </label>

      <label className="field">
        <span className="field-label">Max run seconds</span>
        <input
          type="number"
          min={10}
          max={3600}
          value={limits.maxRunSeconds}
          onChange={(event) =>
            onUpdateLimits({
              maxNodeExecutions: limits.maxNodeExecutions,
              maxRunSeconds: Number(event.target.value),
            })
          }
        />
      </label>
    </div>
  );
}

function IssueList({ issues }: { issues: ValidationIssue[] }) {
  if (issues.length === 0) {
    return null;
  }
  return (
    <ul className="issue-list">
      {issues.map((issue, index) => (
        <li key={`${issue.code}-${index}`} data-severity={issue.severity}>
          <span className="issue-code">{issue.code}</span>
          {issue.message}
        </li>
      ))}
    </ul>
  );
}
