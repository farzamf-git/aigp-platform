// Boxed page layout (owner-approved redesign, 25 Dec): every piece of content sits in a box, collapsed by default.
// A box is a native <details>, so its content stays rendered (same reads, same text) and only its display changes.
// "Expand all" and "Collapse all" open or close every box on the page; the choice is kept for the browser session.
import { useRef, type ReactNode } from "react";
import { Box, ButtonGroup, type ButtonGroupProps } from "@cloudscape-design/components";
import "./Boxes.css";

const BOXES_KEY = "aigp.console.boxes";
export type ChipTone = "ok" | "warn" | "err" | "info" | "neutral";

// The one status chip of a box header.
export function Chip({ tone = "neutral", children }: { tone?: ChipTone; children: ReactNode }) {
  return <span className="aigp-chip" data-tone={tone}>{children}</span>;
}

// One collapsed box: the header line shows the title, one chip, a one-line summary and the primary action.
// tone is the DESIGN.md section type (act, done, attention, live); it sets the box's left accent.
// headAction sits on the header line itself, so it shows while the box is collapsed; its clicks do not toggle the box.
export function Panel({ title, chip, summary, action, headAction, children, label, tone, id, open: opened }: {
  title: ReactNode; chip?: ReactNode; summary?: ReactNode; action?: ReactNode; headAction?: ReactNode; children: ReactNode; label?: string; tone?: "act" | "done" | "attention" | "live"; id?: string;
  open?: boolean; // a guided step: the page opens the current step (item 22); Expand all still opens every box
}) {
  const open = Boolean(opened) || (typeof sessionStorage !== "undefined" && sessionStorage.getItem(BOXES_KEY) === "expanded");
  return <details className="aigp-box" data-box="" data-tone={tone} open={open || undefined} aria-label={label} id={id}>
    <summary><span className="aigp-box-chev" aria-hidden="true" /><span className="aigp-box-title">{title}</span>{chip}
      {summary !== undefined && <span className="aigp-box-summary">{summary}</span>}
      {headAction && <span className="aigp-box-head-action" onClick={event => event.preventDefault()} onKeyUp={event => event.preventDefault()}>{headAction}</span>}</summary>
    {action && <div className="aigp-box-action">{action}</div>}
    <div className="aigp-box-body">{children}</div>
  </details>;
}

// A dashboard or summary box: always open, no toggle.
export function OpenBox({ title, note, children }: { title: ReactNode; note?: ReactNode; children: ReactNode }) {
  return <section className="aigp-open-box"><h2>{title}{note && <small>{note}</small>}</h2>{children}</section>;
}

// The always-open summary at the top of each page.
export function Summary({ children }: { children: ReactNode }) {
  return <OpenBox title="Summary" note="always open">{children}</OpenBox>;
}

// A labelled section of boxes; neighbouring boxes alternate tints.
export function BoxSection({ title, note, children }: { title: ReactNode; note?: ReactNode; children: ReactNode }) {
  return <section className="aigp-box-section"><h2>{title}{note && <small>{note}</small>}</h2><div className="aigp-box-stack">{children}</div></section>;
}

// A key figure inside a summary strip.
export function Kpi({ label, value, tone }: { label: string; value: ReactNode; tone?: ChipTone }) {
  return <div className="aigp-kpi" data-tone={tone}><span>{label}</span><strong>{value}</strong></div>;
}
export function KpiStrip({ label, children }: { label: string; children: ReactNode }) {
  return <div className="aigp-kpi-strip" role="group" aria-label={label}>{children}</div>;
}

// The page body with Expand all and Collapse all; it sets every box below it and remembers the choice.
export function BoxedPage({ children }: { children: ReactNode }) {
  const root = useRef<HTMLDivElement>(null);
  const setAll = (open: boolean) => {
    sessionStorage.setItem(BOXES_KEY, open ? "expanded" : "collapsed");
    root.current?.querySelectorAll<HTMLDetailsElement>("details[data-box]").forEach(box => { box.open = open; });
  };
  return <div className="aigp-boxed-page" ref={root}>
    <div className="aigp-box-tools"><button type="button" onClick={() => setAll(true)}>Expand all</button>
      <button type="button" onClick={() => setAll(false)}>Collapse all</button></div>
    {children}
  </div>;
}

// The read-only detail of one table row (owner option B, 28 Dec): a tinted label / value panel with a plane-colour rule.
// It opens under its row, or sits directly under the table it describes when there is no row.
export function DetailPanel({ label, items }: { label: string; items: { label: string; value: ReactNode }[] }) {
  return <div className="aigp-detail-panel" role="group" aria-label={label}>
    {items.map(item => <div className="aigp-detail-row" key={item.label}><Box variant="span" color="text-body-secondary">{item.label}</Box><span>{item.value}</span></div>)}
  </div>;
}

// One row action: an icon button. text names the action and the row ("Edit rag-team"); it is the tooltip and the aria-label.
export type RowAction = { icon: ButtonGroupProps.IconButton["iconName"]; text: string; onClick?: () => void; disabledReason?: string; loading?: boolean };

// The actions of one table row as separate icon buttons with tooltips. A disabled action stays visible,
// greyed out, with its reason in the tooltip.
export function RowActions({ label, actions }: { label: string; actions: (RowAction | false | null | undefined)[] }) {
  const shown = actions.filter((item): item is RowAction => Boolean(item));
  return <ButtonGroup variant="icon" ariaLabel={label} onItemClick={({ detail }) => shown[Number(detail.id)]?.onClick?.()}
    items={shown.map((item, index) => ({ type: "icon-button", id: String(index), iconName: item.icon, text: item.text, loading: item.loading,
      disabled: Boolean(item.disabledReason), disabledReason: item.disabledReason }))} />;
}
