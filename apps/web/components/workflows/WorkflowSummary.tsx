import type { ValidationIssue, WorkflowDefinition } from '@/lib/api/workflows';
import { NODE_TYPE_LABELS, edgeLabel } from '@/lib/workflow/graph';

/**
 * A list rendering of the same graph the canvas shows.
 *
 * The canvas is a spatial control that a screen reader cannot narrate usefully,
 * so the structure is also available as ordinary text, and it doubles as a
 * quick way to scan a large workflow.
 */
export function WorkflowSummary({
  definition,
  issues = [],
  selectedNodeId,
  onSelectNode,
  onSelectEdge,
}: {
  definition: WorkflowDefinition;
  issues?: ValidationIssue[];
  selectedNodeId?: string | null;
  onSelectNode?: (nodeId: string) => void;
  onSelectEdge?: (edgeId: string) => void;
}) {
  const nodes = definition.nodes ?? [];
  const edges = definition.edges ?? [];

  if (nodes.length === 0) {
    return <p className="panel-note">This workflow has no nodes yet.</p>;
  }

  return (
    <div className="workflow-summary">
      <h3 className="subheading">Nodes</h3>
      <ul className="summary-list">
        {nodes.map((node) => {
          const nodeIssues = issues.filter((issue) => issue.nodeId === node.id);
          const outgoing = edges.filter((edge) => edge.source === node.id);
          return (
            <li key={node.id} data-selected={node.id === selectedNodeId || undefined}>
              {onSelectNode ? (
                <button
                  type="button"
                  className="summary-button"
                  onClick={() => onSelectNode(node.id)}
                >
                  <SummaryNode node={node} outgoing={outgoing.length} issues={nodeIssues.length} />
                </button>
              ) : (
                <SummaryNode node={node} outgoing={outgoing.length} issues={nodeIssues.length} />
              )}
            </li>
          );
        })}
      </ul>

      <h3 className="subheading">Connections</h3>
      {edges.length === 0 ? (
        <p className="panel-note">No connections yet.</p>
      ) : (
        <ul className="summary-list">
          {edges.map((edge) => {
            const edgeIssues = issues.filter((issue) => issue.edgeId === edge.id);
            const body = (
              <>
                <span className="mono">
                  {edge.source} → {edge.target}
                </span>
                <span className="summary-meta">
                  {edgeLabel(edge) || 'always'}
                  {edge.loop ? ` · loop max ${edge.loop.maxIterations}` : ''}
                  {edgeIssues.length ? ` · ${edgeIssues.length} issue(s)` : ''}
                </span>
              </>
            );
            return (
              <li key={edge.id}>
                {onSelectEdge ? (
                  <button
                    type="button"
                    className="summary-button"
                    onClick={() => onSelectEdge(edge.id)}
                  >
                    {body}
                  </button>
                ) : (
                  body
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

function SummaryNode({
  node,
  outgoing,
  issues,
}: {
  node: NonNullable<WorkflowDefinition['nodes']>[number];
  outgoing: number;
  issues: number;
}) {
  return (
    <>
      <span className="mono">{node.id}</span>
      <span className="summary-meta">
        {NODE_TYPE_LABELS[node.type] ?? node.type}
        {node.label ? ` · ${node.label}` : ''} · {outgoing} outgoing
        {issues ? ` · ${issues} issue(s)` : ''}
      </span>
    </>
  );
}
