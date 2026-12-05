import Link from "next/link";

export function Pagination({
  olderHref,
  newestHref,
  hasOlder,
}: {
  olderHref: string;
  newestHref: string;
  hasOlder: boolean;
}) {
  return (
    <div className="pager">
      <Link href={newestHref} className="button button--ghost">
        ← Newest
      </Link>
      {hasOlder ? (
        <Link href={olderHref} className="button button--ghost">
          Older →
        </Link>
      ) : (
        <span className="button button--ghost button--disabled">Older →</span>
      )}
    </div>
  );
}
