// RecentList: 5 rows by default, the count note, and Show more / Refresh only where they can do something.
import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { RecentList, shownText } from "./RecentList";

const rows = Array.from({ length: 12 }, (_, index) => `row-${12 - index}`);
const list = (visible: readonly string[]) => <ul>{visible.map(item => <li key={item}>{item}</li>)}</ul>;

describe("recent list", () => {
  it("shows the newest 5 with Show more, Refresh and the refresh time", () => {
    const html = renderToStaticMarkup(<RecentList items={rows} label="log events" onRefresh={() => undefined}
      refreshedAt={Date.UTC(2026, 11, 25, 5, 6, 7)}>{list}</RecentList>);
    expect(html.match(/<li>/g)).toHaveLength(5);
    expect(html).toContain("row-12");
    expect(html).not.toContain("row-7<");
    expect(html).toContain("Showing 5 of 12");
    expect(html).toContain('aria-label="Show more log events"');
    expect(html).toContain('aria-label="Refresh log events"');
    expect(html).toContain("last refreshed ");
  });
  it("offers Show more when the server has another page, and no buttons for a short one-off list", () => {
    expect(renderToStaticMarkup(<RecentList items={rows.slice(0, 5)} label="spans" hasMore onMore={() => undefined}>{list}</RecentList>))
      .toContain("Show more");
    const short = renderToStaticMarkup(<RecentList items={rows.slice(0, 3)} label="steps">{list}</RecentList>);
    expect(short).not.toContain("Show more");
    expect(short).not.toContain("Refresh");
  });
  it("says the total when known and more available when not", () => {
    expect(shownText(5, 5, 40, true)).toBe("Showing 5 of 40");
    expect(shownText(5, 5, null, true)).toBe("Showing 5, more available");
    expect(shownText(3, 3, undefined, false)).toBe("Showing 3 of 3");
  });
});
