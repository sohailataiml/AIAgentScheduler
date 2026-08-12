import Link from 'next/link';
import { notFound } from 'next/navigation';

import { RunMonitor } from '@/components/runs/RunMonitor';
import { ApiError } from '@/lib/api/client';
import { getRunDetail } from '@/lib/api/runs';

export const dynamic = 'force-dynamic';

export default async function RunDetailPage({ params }: { params: Promise<{ runId: string }> }) {
  const { runId } = await params;

  let run;
  try {
    run = await getRunDetail(runId);
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) {
      notFound();
    }
    throw error;
  }

  return (
    <>
      <section className="page-head">
        <div>
          <p className="eyebrow">
            <Link href="/runs">Runs</Link> / {run.id.slice(0, 8)}
          </p>
          <h1>{run.workflowSlug ?? 'Agent test turn'}</h1>
          <p className="page-lead">
            Started {new Date(run.createdAt).toLocaleString()} by {run.triggerType}
            {run.workflowVersion ? ` · workflow version ${run.workflowVersion}` : ''}.
          </p>
        </div>
      </section>

      <RunMonitor initialRun={run} />
    </>
  );
}
