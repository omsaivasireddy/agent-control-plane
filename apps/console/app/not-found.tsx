import Link from "next/link";

export default function NotFound() {
  return (
    <section className="panel">
      <div className="empty">
        <div className="empty__mark" aria-hidden="true">
          ◌
        </div>
        <h3>Not found</h3>
        <p>
          That run or action does not exist for this tenant, or the id is malformed.
        </p>
        <p style={{ marginTop: 16 }}>
          <Link href="/" className="link">
            Back to overview →
          </Link>
        </p>
      </div>
    </section>
  );
}
