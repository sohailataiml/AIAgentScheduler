import { OperationsDashboard } from '@/components/operations/OperationsDashboard';
import { PlatformStatusPanel } from '@/components/status/PlatformStatusPanel';
import { ApiError } from '@/lib/api/client';
import { fetchPlatformStatus } from '@/lib/api/health';
import { fetchOperationsSnapshot } from '@/lib/api/operations';

// Everything on this page is live dependency state, so it is never prerendered
// or cached.
export const dynamic = 'force-dynamic';

export default async function DashboardPage() {
  const status = await fetchPlatformStatus();

  let snapshot = null;
  let snapshotError: string | null = null;
  try {
    snapshot = await fetchOperationsSnapshot();
  } catch (error) {
    // The status panel below still renders and will usually say why. Losing the
    // dashboard should not lose the diagnosis with it.
    snapshotError = error instanceof ApiError ? error.message : 'Unexpected error.';
  }

  return (
    <>
      <section className="hero">
        <p className="eyebrow">Control plane</p>
        <h1>Durable orchestration for persistent agents.</h1>
        <p>
          Yuno owns workflows, policy, durable state, delivery, and observability. Agent reasoning
          sits behind one runtime port and external conversations behind one channel port, so the
          platform boots, streams, and recovers whether or not either is reachable.
        </p>
      </section>

      {snapshot ? (
        <OperationsDashboard initial={snapshot} />
      ) : (
        <section className="panel">
          <div className="panel-head">
            <h2>Operations unavailable</h2>
          </div>
          <div className="callout" role="alert">
            <p>{snapshotError}</p>
          </div>
        </section>
      )}

      <PlatformStatusPanel status={status} />
    </>
  );
}
