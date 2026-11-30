import { formatInteger } from "@/lib/format";

export function Pagination({ total, limit, offset, onChange, label }: {
  total: number;
  limit: number;
  offset: number;
  onChange: (offset: number) => void;
  label: string;
}) {
  if (total <= limit) return null;
  const first = offset + 1;
  const last = Math.min(offset + limit, total);
  return (
    <nav className="pagination" aria-label={`${label} pages`}>
      <span>{formatInteger(first)}–{formatInteger(last)} of {formatInteger(total)}</span>
      <div>
        <button type="button" className="button" disabled={offset === 0}
          onClick={() => onChange(Math.max(offset - limit, 0))}>Newer</button>
        <button type="button" className="button" disabled={last >= total}
          onClick={() => onChange(offset + limit)}>Older</button>
      </div>
    </nav>
  );
}
