import type { ConversationSummary } from '@/lib/api/governance';

/**
 * Rolling conversation summaries.
 *
 * `coveredThroughSequence` is the point of the panel: it shows how much history
 * the summary stands in for, which is what makes a long conversation cost a
 * fixed amount of context instead of a growing one.
 */
export function SummaryList({ summaries }: { summaries: ConversationSummary[] }) {
  return (
    <section className="panel" aria-labelledby="summaries-heading">
      <div className="panel-head">
        <h2 id="summaries-heading">Conversation summaries</h2>
        <span className="field-hint" data-testid="summary-count">
          {summaries.length} threads
        </span>
      </div>

      {summaries.length === 0 ? (
        <p className="panel-note">
          No thread has grown enough to be folded yet. Once one does, its older turns are compacted
          here and removed from working memory, so retrieval stays bounded.
        </p>
      ) : (
        <ul className="memory-list" data-testid="conversation-summaries">
          {summaries.map((summary) => (
            <li key={summary.id} className="memory-item">
              <div className="memory-meta">
                <span className="tag">{summary.conversationId}</span>
                <span className="field-hint">
                  {summary.coveredThroughSequence} folded · {summary.messageCount} held verbatim
                  {summary.lastSummarisedAt
                    ? ` · ${new Date(summary.lastSummarisedAt).toLocaleString()}`
                    : ''}
                </span>
              </div>
              <p className="memory-content">{summary.summary}</p>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
