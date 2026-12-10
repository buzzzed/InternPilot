import { useVirtualizer } from "@tanstack/react-virtual";
import { useRef, type ReactNode } from "react";
import { cx, Empty } from "./ui";

export interface Column<T> {
  key: string;
  header: string;
  width: string; // CSS grid track, e.g. "minmax(160px,2fr)" or "72px"
  render: (row: T) => ReactNode;
  sortable?: boolean;
  align?: "left" | "right";
}

interface Props<T> {
  rows: T[];
  columns: Column<T>[];
  rowKey: (row: T) => string | number;
  onRowClick?: (row: T) => void;
  sort?: { key: string; desc: boolean };
  onSort?: (key: string) => void;
  height?: number;
  rowHeight?: number;
  empty?: ReactNode;
  selected?: Set<string | number>;
  onToggle?: (row: T) => void;
  label: string;
}

/**
 * Virtualized grid table: only the visible rows are in the DOM, so a 200-row page (or a 500-line log) renders as
 * ~25 elements. Sorting is server-side; the header only reports which column was clicked.
 */
export function DataTable<T>({
  rows, columns, rowKey, onRowClick, sort, onSort, height = 560, rowHeight = 34, empty, selected, onToggle, label,
}: Props<T>) {
  const parent = useRef<HTMLDivElement>(null);
  const v = useVirtualizer({ count: rows.length, getScrollElement: () => parent.current, estimateSize: () => rowHeight, overscan: 8 });
  const template = (onToggle ? "28px " : "") + columns.map((c) => c.width).join(" ");
  return (
    <div role="table" aria-label={label} aria-rowcount={rows.length} className="overflow-hidden text-[12px]">
      <div role="row" className="grid h-8 items-center border-b border-line px-3 text-[11px] text-ink-3" style={{ gridTemplateColumns: template }}>
        {onToggle && <span />}
        {columns.map((c) => {
          const active = sort?.key === c.key;
          const content = <>{c.header}{active && <span aria-hidden>{sort!.desc ? " ↓" : " ↑"}</span>}</>;
          return (
            <div key={c.key} role="columnheader" aria-sort={active ? (sort!.desc ? "descending" : "ascending") : undefined}
              className={cx("truncate pr-3", c.align === "right" && "text-right")}>
              {c.sortable && onSort
                ? <button className={cx("hover:text-ink", active && "text-ink")} onClick={() => onSort(c.key)}>{content}</button>
                : content}
            </div>
          );
        })}
      </div>
      {rows.length === 0 ? (empty ?? <Empty>No rows</Empty>) : (
        <div ref={parent} style={{ maxHeight: height }} className="overflow-y-auto">
          <div style={{ height: v.getTotalSize(), position: "relative" }}>
            {v.getVirtualItems().map((vi) => {
              const row = rows[vi.index]!;
              const k = rowKey(row);
              return (
                <div
                  key={k}
                  role="row"
                  data-index={vi.index}
                  onClick={onRowClick ? () => onRowClick(row) : undefined}
                  className={cx(
                    "absolute left-0 grid w-full items-center border-b border-line/60 px-3",
                    onRowClick && "cursor-pointer hover:bg-hover",
                    selected?.has(k) && "bg-accent/10",
                  )}
                  style={{ height: rowHeight, transform: `translateY(${vi.start}px)`, gridTemplateColumns: template }}
                >
                  {onToggle && (
                    <input type="checkbox" aria-label="Select row" checked={selected?.has(k) ?? false}
                      onClick={(e) => e.stopPropagation()} onChange={() => onToggle(row)} className="accent-[#e9c896]" />
                  )}
                  {columns.map((c) => (
                    <div key={c.key} role="cell" className={cx("min-w-0 truncate pr-3", c.align === "right" && "num text-right")}>{c.render(row)}</div>
                  ))}
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}

export function Pager({ offset, limit, total, onChange }: { offset: number; limit: number; total: number; onChange: (o: number) => void }) {
  const end = Math.min(offset + limit, total);
  return (
    <div className="flex items-center justify-between border-t border-line px-3 py-2 text-[11px] text-ink-3">
      <span className="num">{total ? `${offset + 1}–${end} of ${total.toLocaleString()}` : "0 results"}</span>
      <span className="flex gap-1">
        <button className="rounded px-2 py-0.5 hover:bg-hover disabled:opacity-30" disabled={offset === 0} onClick={() => onChange(Math.max(0, offset - limit))}>Previous</button>
        <button className="rounded px-2 py-0.5 hover:bg-hover disabled:opacity-30" disabled={end >= total} onClick={() => onChange(offset + limit)}>Next</button>
      </span>
    </div>
  );
}
