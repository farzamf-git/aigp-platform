// Owner rule: hashes and digests are hidden by default. The UI shows a friendly label and a
// small "Show hash" toggle; the raw value stays in the DOM (hidden) so specs can read it.
import { CopyToClipboard } from "@cloudscape-design/components";
import { useState } from "react";

const TOGGLE = { background: "none", border: "none", padding: 0, color: "inherit", font: "inherit", textDecoration: "underline", cursor: "pointer" } as const;

export function HashValue({ value, friendly }: { value?: string | null; friendly: string }) {
  const [shown, setShown] = useState(false);
  if (!value) return <span>{friendly}</span>;
  return <span className="hash-value">
    <span>{friendly}</span>{" "}
    {/* A native button in the text colour: the link blue is below 4.5:1 on a highlighted (blue) row or alert. */}
    <button type="button" style={TOGGLE} aria-label={`${shown ? "Hide" : "Show"} hash for ${friendly}`} aria-expanded={shown} onClick={() => setShown(!shown)}>{shown ? "Hide hash" : "Show hash"}</button>
    <span hidden={!shown}>{" "}<code className="reference" data-hash={value}>{value}</code>
      {shown && <CopyToClipboard variant="icon" textToCopy={value} copyButtonAriaLabel={`Copy hash for ${friendly}`} copySuccessText="Hash copied" copyErrorText="Copy failed" />}</span>
  </span>;
}

// Generic friendly label for an actor reference: the page has no directory lookup, so never guess a name.
export const actorLabel = (ref?: string | null) => !ref ? "a Console user" : /^actor:|^[0-9a-f]{64}$/i.test(ref) ? "a Console user" : ref;

// A server sentence that may name digests: each sha256 value inside it sits behind its own "Show hash".
export function WithHashes({ text }: { text: string }) {
  const parts = text.split(/(sha256:[0-9a-f]{64})/i);
  return <>{parts.map((part, index) => index % 2 ? <HashValue key={index} value={part} friendly="digest" /> : part)}</>;
}
