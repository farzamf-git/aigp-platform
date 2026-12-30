// The Execute deploy view (owner-approved mock, 28 Dec): under the selected step, tiles with live status and, for
// Deploy, the stack's resources grouped by AWS service in dependency-depth columns with "needs" arrows from the
// approved template. Clicking a tile opens its side panel: status, needs, its own stack events, the failure reason
// with the step's retry action, AWS links and the raw events. One tile and one panel component serve every step.
import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import type * as Wire from "./contracts.generated";
import { GROUP_NAME, USUALLY, resourceName, resourceRows, type ResourceState } from "./NativeViews";
import { useNow } from "./ui";
import "./DeployTiles.css";

export type Link = { label: string; href: string };
export type Tile = { id: string; name: string; type?: string; state: ResourceState; detail?: string; started?: number; ended?: number;
  usually?: string; needs?: string[]; neededBy?: string[]; events?: Wire.StackEvent[]; reason?: string | null; links?: Link[]; members?: Tile[]; raw?: string; change?: string };
export type Column = { name: string; tiles: Tile[] };

const LABEL: Record<ResourceState, string> = { done: "done", running: "running", waiting: "waiting", failed: "failed" };
export const clock = (ms: number) => { const s = Math.max(0, Math.round(ms / 1000)); return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`; };
const time = (at: string) => new Date(at).toTimeString().slice(0, 8);

// Console deep links, built from the Region and names the API returns; null when a value is missing (no link).
// The console host follows the Region's partition: aws-cn and aws-us-gov have their own consoles.
export const consoleHost = (region: string) => region.startsWith("cn-") ? "console.amazonaws.cn"
  : region.startsWith("us-gov-") ? "console.amazonaws-us-gov.com" : `${region}.console.aws.amazon.com`;
const consoleUrl = (region: string | null | undefined, path: string) => region ? `https://${consoleHost(region)}/${path}` : null;
export const stackEventsUrl = (region: string | null | undefined, stack: string) =>
  consoleUrl(region, `cloudformation/home?region=${region}#/stacks/events?stackId=${encodeURIComponent(stack)}`);
const stackResourcesUrl = (region: string | null | undefined, stack: string) =>
  consoleUrl(region, `cloudformation/home?region=${region}#/stacks/resources?stackId=${encodeURIComponent(stack)}`);
// The CloudWatch Logs console encodes its hash path twice ("/" -> "$252F", "?" -> "$3F").
export const logGroupUrl = (region: string | null | undefined, group: string, from?: number, to?: number) => {
  const window = from ? `$3Fstart$3D${from}${to ? `$26end$3D${to}` : ""}` : "";
  return consoleUrl(region, `cloudwatch/home?region=${region}#logsV2:log-groups/log-group/${encodeURIComponent(group).replace(/%/g, "$25")}/log-events${window}`);
};
export const lambdaLogsUrl = (region: string | null | undefined, fn: string | null | undefined, from?: number, to?: number) =>
  fn ? logGroupUrl(region, `/aws/lambda/${fn}`, from, to) : null;

// AWS::RDS::DBInstance -> RDS; Custom::X and AWS::CloudFormation::CustomResource -> Custom; the friendly map may rename.
export const serviceOf = (type: string) => type.startsWith("Custom::") || type === "AWS::CloudFormation::CustomResource" ? "Custom" : type.split("::")[1] ?? "Other";
const groupName = (service: string) => GROUP_NAME[service] ?? service;

// Depth = longest "needs" chain below a resource (0: needs nothing in this stack).
export function depths(ids: string[], needs: Map<string, string[]>): Map<string, number> {
  const out = new Map<string, number>(), visiting = new Set<string>();
  const depth = (id: string): number => {
    if (out.has(id)) return out.get(id)!;
    if (visiting.has(id)) return 0;  // a cycle (CloudFormation refuses one): stop rather than loop
    visiting.add(id);
    const d = Math.max(-1, ...(needs.get(id) ?? []).filter(other => ids.includes(other)).map(depth)) + 1;
    visiting.delete(id); out.set(id, d);
    return d;
  };
  ids.forEach(depth);
  return out;
}

// The events of the stack's current operation: newer than its newest stack-level *_IN_PROGRESS start.
function currentEvents(events: Wire.StackEvent[], stack: string) {
  const start = events.findIndex(item => item.logical_id === stack && /^(CREATE|UPDATE|DELETE)_IN_PROGRESS$/.test(item.status));
  return start === -1 ? events : events.slice(0, start + 1);
}

type DeployInput = { data: Wire.StackDeployState | null; progress: Wire.StackProgress | null; seen: ReadonlySet<string>; stackDone: boolean;
  events: Wire.StackEvent[] };
// The Deploy columns: one tile per change-set resource, its status from the stack events, grouped by service.
export function deployColumns({ data, progress, seen, stackDone, events }: DeployInput): { columns: Column[]; tiles: Tile[]; done: number; total: number } {
  const stack = data?.stack_name ?? "";
  const rows = resourceRows(data?.changes ?? [], progress, seen, stackDone).rows;
  const ops = currentEvents(events, stack).filter(item => item.logical_id !== stack);
  const needs = new Map<string, string[]>();
  for (const edge of data?.edges ?? []) { const [from, to] = edge.split(" "); needs.set(from, [...(needs.get(from) ?? []), to]); }
  const ids = rows.map(row => row.logicalId), depth = depths(ids, needs);
  const change = new Map((data?.changes ?? []).map(item => [item.split(" ")[1], item.split(" ")[0]]));  // "Add X Type": the reviewed action
  const failingStack = /FAILED|ROLLBACK/.test(data?.stack_status ?? "");
  const functionOf = new Map((data?.custom_functions ?? []).map(item => item.split(" ") as [string, string]));  // "A F": A's ServiceToken Lambda
  const tiles: Tile[] = rows.map(row => {
    const own = ops.filter(item => item.logical_id === row.logicalId);  // newest first
    const latest = own[0], first = own.at(-1);
    const state: ResourceState = stackDone ? "done" : latest && /FAILED$/.test(latest.status) ? "failed"
      : latest && /IN_PROGRESS$/.test(latest.status) ? "running" : latest && /_COMPLETE$/.test(latest.status) && !/ROLLBACK|DELETE/.test(latest.status) ? "done" : row.state;
    const ended = latest && state !== "running" ? Date.parse(latest.at) : undefined, started = first ? Date.parse(first.at) : undefined;
    const lambda = lambdaLogsUrl(data?.region, functionOf.get(row.logicalId), started ? started - 60_000 : undefined, ended ? ended + 60_000 : undefined);
    return { id: row.logicalId, name: row.name, type: row.type, state, change: change.get(row.logicalId), events: own, started, ended,
      usually: USUALLY[row.type], needs: (needs.get(row.logicalId) ?? []).filter(id => ids.includes(id)),
      neededBy: ids.filter(id => needs.get(id)?.includes(row.logicalId)),
      reason: state === "failed" ? own.find(item => /FAILED$/.test(item.status))?.reason ?? row.reason : null,
      links: [...[stackResourcesUrl(data?.region, stack)].flatMap(href => href ? [{ label: "Open in AWS", href }] : []),
        ...(lambda ? [{ label: "Lambda logs", href: lambda }] : [])] };
  });
  const byId = new Map(tiles.map(tile => [tile.id, tile]));
  // A waiting resource behind a failed one, while the stack fails, will not start: it names what it needs.
  const failedBelow = (id: string, seenIds = new Set<string>()): string | null => {
    for (const other of byId.get(id)?.needs ?? []) {
      if (seenIds.has(other)) continue; seenIds.add(other);
      if (byId.get(other)?.state === "failed") return other;
      const deeper = failedBelow(other, seenIds); if (deeper) return deeper;
    }
    return null;
  };
  for (const tile of tiles) if (failingStack && tile.state === "waiting") { const blocker = failedBelow(tile.id); if (blocker) tile.detail = `not started (needs ${byId.get(blocker)!.name})`; }
  const groups = new Map<string, Tile[]>();
  for (const tile of tiles) { const name = groupName(serviceOf(tile.type ?? "")); groups.set(name, [...(groups.get(name) ?? []), tile]); }
  const columns = [...groups].map(([name, items]) => ({ name, depth: Math.min(...items.map(item => depth.get(item.id) ?? 0)), tiles: fold(items) }))
    .sort((a, b) => a.depth - b.depth || a.name.localeCompare(b.name)).map(({ name, tiles: list }) => ({ name, tiles: list }));
  return { columns, tiles, done: tiles.filter(tile => tile.state === "done").length, total: tiles.length };
}

// More than three resources of one type fold into one tile ("IAM roles (12)"); its state is the worst member's.
const FOLD_AT = 3;
function fold(items: Tile[]): Tile[] {
  const byType = new Map<string, Tile[]>();
  for (const item of items) byType.set(item.type ?? "", [...(byType.get(item.type ?? "") ?? []), item]);
  return [...byType].flatMap(([type, list]) => list.length <= FOLD_AT ? list : [{
    id: `fold:${type}`, name: `${resourceName(type, type)}s (${list.length})`, type, members: list,
    state: (["failed", "running", "waiting", "done"] as const).find(state => list.some(item => item.state === state)) ?? "waiting",
    detail: `${list.filter(item => item.state === "done").length} of ${list.length} done`,
    needs: [...new Set(list.flatMap(item => item.needs ?? []))], neededBy: [...new Set(list.flatMap(item => item.neededBy ?? []))] } as Tile]);
}

function TileStatus({ tile }: { tile: Tile }) {
  const now = useNow();
  if (tile.detail) return <>{tile.state === "failed" ? "failed · " : ""}{tile.detail}</>;
  if (tile.state === "running" && tile.started) return <>running · {clock(now - tile.started)}</>;
  if (tile.state === "done" && tile.started && tile.ended) return <>done · {clock(tile.ended - tile.started)}</>;
  return <>{tile.state === "failed" ? "failed · click for reason" : LABEL[tile.state]}</>;
}

function TileButton({ tile, selected, onPick }: { tile: Tile; selected: boolean; onPick: (id: string) => void }) {
  return <button type="button" className="deploy-tile" data-state={tile.state} aria-pressed={selected} data-tile={tile.id} onClick={() => onPick(tile.id)}>
    <span className="deploy-tile-name"><span className="deploy-dot" data-state={tile.state} />{tile.name}</span>
    <span className="deploy-tile-status"><TileStatus tile={tile} /></span>
    {tile.type && <span className="deploy-tile-type" title={tile.type}>{tile.change ? `${tile.change} · ` : ""}{tile.type}</span>}
  </button>;
}

// The tile canvas: columns of tiles with arrows from each tile to what it needs (none without edges).
export function TileCanvas({ columns, selected, onPick, label, arrows = true }: { columns: Column[]; selected: string | null; onPick: (id: string) => void; label: string; arrows?: boolean }) {
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const box = useRef<HTMLDivElement>(null), [paths, setPaths] = useState<{ d: string; hot: boolean }[]>([]);
  const shown = columns.map(column => ({ ...column, tiles: column.tiles.flatMap(tile => tile.members && open[tile.id] ? [tile, ...tile.members] : [tile]) }));
  const visible = new Map<string, string>();  // resource id -> the tile id on screen (a folded member draws from its fold)
  for (const column of shown) for (const tile of column.tiles) { visible.set(tile.id, tile.id); for (const member of tile.members ?? []) if (!open[tile.id]) visible.set(member.id, tile.id); }
  const all = shown.flatMap(column => column.tiles);
  const key = JSON.stringify([all.map(tile => [tile.id, tile.state, tile.detail]), selected, open]);
  useLayoutEffect(() => {
    const root = box.current; if (!root || !arrows) return;
    const draw = () => {
      const base = root.getBoundingClientRect(), out: { d: string; hot: boolean }[] = [], done = new Set<string>();
      for (const tile of all) for (const need of tile.members && open[tile.id] ? [] : tile.needs ?? []) {
        const from = visible.get(need), to = tile.id, pair = `${from}>${to}`;
        if (!from || from === to || done.has(pair)) continue; done.add(pair);
        const a = root.querySelector(`[data-tile="${CSS.escape(from)}"]`)?.getBoundingClientRect(), c = root.querySelector(`[data-tile="${CSS.escape(to)}"]`)?.getBoundingClientRect();
        if (!a || !c) continue;
        const same = Math.abs(a.left - c.left) < 5, fwd = a.left < c.left;
        const x1 = same ? a.left + 20 - base.left : (fwd ? a.right : a.left) - base.left, y1 = same ? a.bottom - base.top : a.top + a.height / 2 - base.top;
        const x2 = same ? c.left + 20 - base.left : (fwd ? c.left : c.right) - base.left, y2 = same ? c.top - base.top : c.top + c.height / 2 - base.top, mx = (x1 + x2) / 2;
        out.push({ d: same ? `M${x1} ${y1} L${x2} ${y2}` : `M${x1} ${y1} C${mx} ${y1} ${mx} ${y2} ${x2} ${y2}`, hot: Boolean(selected && (selected === from || selected === to)) });
      }
      setPaths(out);
    };
    draw();
    window.addEventListener("resize", draw);
    return () => window.removeEventListener("resize", draw);
  }, [key, arrows]);  // eslint-disable-line react-hooks/exhaustive-deps
  const pick = (id: string) => { const tile = all.find(item => item.id === id); if (tile?.members) setOpen(previous => ({ ...previous, [id]: !previous[id] })); onPick(id); };
  return <div className="deploy-canvas" ref={box} role="group" aria-label={label} style={{ gridTemplateColumns: arrows ? `repeat(${Math.max(1, shown.length)}, minmax(112px, 1fr))` : "1fr" }}>
    {shown.map(column => <div key={column.name} className={arrows ? "deploy-column" : "deploy-column deploy-column-wrap"}><h3>{column.name}</h3>
      {column.tiles.map(tile => <TileButton key={tile.id} tile={tile} selected={selected === tile.id} onPick={pick} />)}</div>)}
    {arrows && <svg className="deploy-arrows" aria-hidden="true"><defs>
      <marker id="deploy-arrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0L8 4L0 8z" fill="#5f6b7a" /></marker>
      <marker id="deploy-arrow-hot" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0L8 4L0 8z" fill="#539fe5" /></marker></defs>
      {paths.map((path, index) => <path key={index} d={path.d} fill="none" stroke={path.hot ? "#539fe5" : "#5f6b7a"} strokeWidth={path.hot ? 2 : 1.4}
        opacity={selected && !path.hot ? 0.25 : 1} markerEnd={`url(#${path.hot ? "deploy-arrow-hot" : "deploy-arrow"})`} />)}</svg>}
  </div>;
}

// The side panel of the selected tile; action is the step's existing retry, shown in the failure box.
export function TilePanel({ tile, names, action, empty = "Click a tile to see its timeline, logs and AWS links." }: { tile: Tile | undefined; names: (id: string) => string; action?: ReactNode; empty?: string }) {
  const now = useNow();
  if (!tile) return <aside className="deploy-side" aria-label="Tile detail"><div className="deploy-side-empty">{empty}</div></aside>;
  const events = tile.events ?? [];
  return <aside className="deploy-side" aria-label="Tile detail">
    <h2><span className="deploy-dot" data-state={tile.state} />{tile.name}</h2>
    {tile.type && <div className="deploy-side-meta">{tile.type}</div>}
    {tile.state === "failed" && <div className="deploy-side-error"><strong>Why it failed:</strong> {tile.reason ?? tile.detail ?? "no reason given"}{action && <div className="deploy-side-action">{action}</div>}</div>}
    <dl className="deploy-kv">
      <dt>Status</dt><dd data-state={tile.state}>{LABEL[tile.state]}{tile.state === "running" && tile.started ? ` · ${clock(now - tile.started)}` : tile.state === "done" && tile.started && tile.ended ? ` · ${clock(tile.ended - tile.started)}` : ""}
        {tile.usually && tile.state === "running" ? ` (this type usually takes ${tile.usually})` : ""}{tile.detail && tile.state !== "failed" ? ` · ${tile.detail}` : ""}</dd>
      {!tile.id.startsWith("fold:") && tile.type && <><dt>Logical ID</dt><dd><code>{tile.id}</code></dd></>}
      {tile.change && <><dt>Change set</dt><dd>{tile.change}</dd></>}
      {tile.needs && <><dt>Needs</dt><dd>{tile.needs.map(names).join(", ") || "nothing"}</dd></>}
      {tile.neededBy && <><dt>Needed by</dt><dd>{tile.neededBy.map(names).join(", ") || "nothing"}</dd></>}
      {tile.members && <><dt>Resources</dt><dd>{tile.members.map(item => `${item.id} (${LABEL[item.state]})`).join(", ")}</dd></>}
    </dl>
    {tile.type && !tile.members && <><div className="deploy-side-label">Timeline</div>
      <ul className="deploy-timeline">{events.length ? [...events].reverse().map(item => <li key={`${item.at}${item.status}`} data-state={/FAILED$/.test(item.status) ? "failed" : /IN_PROGRESS$/.test(item.status) ? "running" : "done"}>
        <time>{time(item.at)}</time>{item.status}{item.reason ? `: ${item.reason}` : ""}</li>) : <li>not started</li>}</ul></>}
    {tile.links && tile.links.length > 0 && <div className="deploy-links">{tile.links.map(link => <a key={link.label} href={link.href} target="_blank" rel="noreferrer">{link.label} ↗</a>)}</div>}
    {tile.raw && <details className="deploy-raw"><summary>Show definition</summary><pre>{tile.raw}</pre></details>}
    {events.length > 0 && <details className="deploy-raw"><summary>Show raw events</summary><pre>{events.map(item => `${item.at}  ${item.logical_id}  ${item.status}${item.reason ? `  ${item.reason}` : ""}`).join("\n")}</pre></details>}
  </aside>;
}

// Level 2 and 3 together: a header line, the canvas and the side panel of the selected tile.
export function StepTiles({ header, columns, tiles, label, action, arrows }: { header: ReactNode; columns: Column[]; tiles: Tile[]; label: string; action?: ReactNode; arrows?: boolean }) {
  const [selected, setSelected] = useState<string | null>(null);
  const failed = tiles.find(tile => tile.state === "failed")?.id;
  const pick = selected ?? failed ?? null;  // a failed tile opens on its own
  const all = [...tiles, ...columns.flatMap(column => column.tiles)];
  const names = (id: string) => all.find(tile => tile.id === id)?.name ?? id;
  return <div className="deploy-view">
    <div className="deploy-main"><div className="deploy-head">{header}</div>
      {tiles.length ? <div className="deploy-scroll"><TileCanvas columns={columns} selected={pick} onPick={setSelected} label={label} arrows={arrows} /></div> : <div className="deploy-side-empty">Nothing to show yet.</div>}
      {arrows && <div className="deploy-legend">Arrows show "needs", read from the approved template (DependsOn, Ref, GetAtt, Sub). Tiles come from this use case's change set.</div>}
    </div>
    <TilePanel tile={all.find(tile => tile.id === pick)} names={names} action={action} />
  </div>;
}
