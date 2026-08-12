import { StatusPill } from '@/components/status/StatusPill';
import type { GuardrailDecision } from '@/lib/api/governance';

const DECISION_TONE: Record<string, string> = {
  block: 'error',
  redact: 'degraded',
  require_approval: 'queued',
  allow: 'ok',
};

/**
 * Every guardrail block and redaction, with the rule that caused it.
 *
 * Deliberately shows a content hash and a match count rather than the offending
 * value: the audit trail must be able to prove what happened without becoming
 * the leak itself.
 */
export function GuardrailLog({ decisions }: { decisions: GuardrailDecision[] }) {
  return (
    <section className="panel" aria-labelledby="guardrails-heading">
      <div className="panel-head">
        <h2 id="guardrails-heading">Guardrail decisions</h2>
        <span className="field-hint" data-testid="guardrail-count">
          {decisions.length} recorded
        </span>
      </div>

      {decisions.length === 0 ? (
        <p className="panel-note">
          Nothing blocked or redacted. Only non-permitted outcomes are recorded, so an empty list
          means every turn passed its checks rather than that nothing was checked.
        </p>
      ) : (
        <ul className="summary-list" data-testid="guardrail-decisions">
          {decisions.map((decision) => (
            <li key={decision.id}>
              <div className="summary-button" data-decision-id={decision.id}>
                <span className="mono">
                  {decision.stage.replace(/_/g, ' ')} · {decision.rule}
                </span>
                <span className="summary-meta">
                  {decision.reason} · {decision.matchCount} match
                  {decision.matchCount === 1 ? '' : 'es'} ·{' '}
                  {new Date(decision.createdAt).toLocaleString()}
                  {decision.contentHash ? ` · sha256:${decision.contentHash.slice(0, 12)}` : ''}
                </span>
              </div>
              <StatusPill
                status={DECISION_TONE[decision.decision] ?? 'running'}
                label={decision.decision}
              />
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
