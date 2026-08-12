'use client';

export default function GlobalError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  return (
    <section className="panel" role="alert">
      <div className="panel-head">
        <h2>Something went wrong</h2>
      </div>
      <div className="callout">
        <h3>The console could not render this page</h3>
        <p>{error.message}</p>
        {error.digest ? <p>Reference: {error.digest}</p> : null}
      </div>
      <p className="panel-note">
        <button type="button" onClick={reset}>
          Try again
        </button>
      </p>
    </section>
  );
}
