// RecentList: the one behaviour of every trace, log and event list. It shows the newest 5 rows, "Show more" adds the
// next 5 (or 10) from what is loaded and then asks the server for its next page, and "Refresh" queries again.
import { useState, type ReactNode } from "react";
import { Box, Button, SpaceBetween } from "@cloudscape-design/components";

export const RECENT_PAGE = 5;

export type RecentListProps<T> = {
  /** Every row loaded so far, newest first. */
  items: readonly T[];
  /** What the rows are, for the button names ("audit records"). */
  label: string;
  /** All rows the source holds, when it says; otherwise the loaded count once the server has no more. */
  total?: number | null;
  /** The server holds rows beyond `items`; `onMore` reads its next page. */
  hasMore?: boolean;
  onMore?: () => void;
  loadingMore?: boolean;
  /** Query again; left out where the list is a one-off result with nothing to re-read. */
  onRefresh?: () => void;
  refreshing?: boolean;
  /** When the rows were last read (epoch ms, the query's dataUpdatedAt). */
  refreshedAt?: number;
  step?: 5 | 10;
  children: (visible: readonly T[]) => ReactNode;
};

export const clockTime = (at: number) => new Date(at).toLocaleTimeString("en-GB", { hour12: false });

/** The "showing N of M" note: the total when known, "more available" when more rows exist past the shown ones. */
export function shownText(shown: number, loaded: number, total: number | null | undefined, hasMore: boolean) {
  if (total !== null && total !== undefined) return `Showing ${shown} of ${total}`;
  if (!hasMore) return `Showing ${shown} of ${loaded}`;
  return `Showing ${shown}, more available`;
}

export function RecentList<T>({ items, label, total, hasMore = false, onMore, loadingMore, onRefresh, refreshing, refreshedAt,
  step = RECENT_PAGE, children }: RecentListProps<T>) {
  const [count, setCount] = useState(RECENT_PAGE);
  const visible = items.slice(0, count);
  const more = count < items.length || (hasMore && Boolean(onMore));
  const showMore = () => {
    if (count + step > items.length && hasMore) onMore?.();
    setCount(count + step);
  };
  return <SpaceBetween size="xs">
    {children(visible)}
    <SpaceBetween direction="horizontal" size="xs" alignItems="center">
      <Box variant="small" color="text-body-secondary">{shownText(visible.length, items.length, total, hasMore)}</Box>
      {more && <Button ariaLabel={`Show more ${label}`} loading={loadingMore} onClick={showMore}>Show more</Button>}
      {onRefresh && <Button ariaLabel={`Refresh ${label}`} iconName="refresh" loading={refreshing} onClick={() => { setCount(RECENT_PAGE); onRefresh(); }}>Refresh</Button>}
      {onRefresh && refreshedAt ? <Box variant="small" color="text-body-secondary">last refreshed {clockTime(refreshedAt)}</Box> : null}
    </SpaceBetween>
  </SpaceBetween>;
}
