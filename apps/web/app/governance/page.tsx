import { GuardrailLog } from '@/components/governance/GuardrailLog';
import { ScheduleBoard } from '@/components/governance/ScheduleBoard';
import { SummaryList } from '@/components/governance/SummaryList';
import { ApiError } from '@/lib/api/client';
import {
  listConversationSummaries,
  listGuardrailDecisions,
  listOccurrences,
  listSchedules,
} from '@/lib/api/governance';

export const dynamic = 'force-dynamic';
export const metadata = { title: 'Governance' };

export default async function GovernancePage() {
  let schedules;
  let occurrences;
  let summaries;
  let decisions;
  try {
    [schedules, occurrences, summaries, decisions] = await Promise.all([
      listSchedules(),
      listOccurrences(),
      listConversationSummaries(),
      listGuardrailDecisions(),
    ]);
  } catch (error) {
    return (
      <section className="panel">
        <div className="panel-head">
          <h2>Governance unavailable</h2>
        </div>
        <div className="callout" role="alert">
          <p>{error instanceof ApiError ? error.message : 'Unexpected error.'}</p>
        </div>
      </section>
    );
  }

  return (
    <>
      <section className="page-head">
        <div>
          <p className="eyebrow">Governance</p>
          <h1>Schedules, memory, and guardrails</h1>
          <p className="page-lead">
            What the platform decided, and why. Each firing is a durable row keyed by schedule and
            instant, each thread is compacted into a bounded summary, and each guardrail outcome
            records the rule that fired — with a hash rather than the content, so the record cannot
            become the leak.
          </p>
        </div>
      </section>

      <ScheduleBoard schedules={schedules} occurrences={occurrences.items} />
      <SummaryList summaries={summaries.items} />
      <GuardrailLog decisions={decisions.items} />
    </>
  );
}
