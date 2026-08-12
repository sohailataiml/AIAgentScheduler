import { StatusPill } from '@/components/status/StatusPill';
import type { ScheduleOccurrence, ScheduleRead } from '@/lib/api/governance';

const OCCURRENCE_TONE: Record<string, string> = {
  pending: 'queued',
  leased: 'running',
  started: 'ok',
  skipped: 'degraded',
  failed: 'error',
};

function describe(schedule: ScheduleRead): string {
  if (schedule.kind === 'interval') {
    return `every ${schedule.intervalSeconds}s`;
  }
  if (schedule.kind === 'one_shot') {
    return schedule.runAt ? `once at ${new Date(schedule.runAt).toLocaleString()}` : 'once';
  }
  return `${schedule.cron} (${schedule.timezone})`;
}

/**
 * Schedules and what they actually fired.
 *
 * The occurrence list is the point: a schedule's configuration says what should
 * happen, and only the occurrences say what did - including the firings that
 * were deliberately skipped after a missed window.
 */
export function ScheduleBoard({
  schedules,
  occurrences,
}: {
  schedules: ScheduleRead[];
  occurrences: ScheduleOccurrence[];
}) {
  const bySchedule = new Map(schedules.map((schedule) => [schedule.id, schedule]));

  return (
    <>
      <section className="panel" aria-labelledby="schedules-heading">
        <div className="panel-head">
          <h2 id="schedules-heading">Schedules</h2>
          <span className="field-hint" data-testid="schedule-count">
            {schedules.length} configured
          </span>
        </div>

        {schedules.length === 0 ? (
          <p className="panel-note">
            No schedules yet. Add one from an agent’s page: cron, a fixed interval, or a single
            future moment.
          </p>
        ) : (
          <ul className="summary-list" data-testid="schedules">
            {schedules.map((schedule) => (
              <li key={schedule.id}>
                <div className="summary-button" data-schedule-id={schedule.id}>
                  <span className="mono">{describe(schedule)}</span>
                  <span className="summary-meta">
                    {schedule.kind} · {schedule.misfirePolicy.replace(/_/g, ' ')} ·{' '}
                    {schedule.fireCount} fired
                    {schedule.nextFireAt
                      ? ` · next ${new Date(schedule.nextFireAt).toLocaleString()}`
                      : ' · no cursor'}
                  </span>
                </div>
                <StatusPill
                  status={schedule.enabled ? 'ok' : 'degraded'}
                  label={schedule.enabled ? 'enabled' : 'disabled'}
                />
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="panel" aria-labelledby="occurrences-heading">
        <div className="panel-head">
          <h2 id="occurrences-heading">Firings</h2>
          <span className="field-hint">{occurrences.length} recorded</span>
        </div>

        {occurrences.length === 0 ? (
          <p className="panel-note">
            Nothing has fired yet. Each firing becomes a row here, uniquely keyed by schedule and
            instant, which is what stops a restart from firing the same minute twice.
          </p>
        ) : (
          <ul className="summary-list" data-testid="occurrences">
            {occurrences.map((occurrence) => (
              <li key={occurrence.id}>
                <div className="summary-button" data-occurrence-id={occurrence.id}>
                  <span className="mono">{new Date(occurrence.scheduledFor).toLocaleString()}</span>
                  <span className="summary-meta">
                    {bySchedule.get(occurrence.scheduleId)
                      ? describe(bySchedule.get(occurrence.scheduleId)!)
                      : 'deleted schedule'}
                    {occurrence.errorMessage ? ` · ${occurrence.errorMessage}` : ''}
                  </span>
                </div>
                <StatusPill
                  status={OCCURRENCE_TONE[occurrence.status] ?? 'running'}
                  label={occurrence.status}
                />
              </li>
            ))}
          </ul>
        )}
      </section>
    </>
  );
}
