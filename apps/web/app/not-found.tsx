import Link from 'next/link';

export default function NotFound() {
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Page not found</h2>
      </div>
      <p className="panel-note">
        That route does not exist in the Yuno console. <Link href="/">Return to status</Link>.
      </p>
    </section>
  );
}
