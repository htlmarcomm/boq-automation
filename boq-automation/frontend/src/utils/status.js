export const live = (d) => d.mappings.filter((m) => m.status !== "incorrect");

export function lineStatus(d) {
  if (d.status === "skipped") return "skipped";
  if (d.status === "incomplete") return "incomplete";
  if (d.status === "zero") return "zero";
  if (d.status === "non_billable") return "non_billable";
  if (d.status === "mapped") return "preserved";
  const ms = live(d);
  if (d.status === "scope_review" && !ms.length) return "scope_review";
  if (!ms.length) return "unmatched";
  if (ms.every((m) => m.status === "approved")) return d.flagged ? "review" : d.unmatched.length ? "partial" : "approved";
  if (d.flagged || d.unmatched.length || ms.some((m) => m.status === "review")) return "review";
  return "matched";
}

export function componentStatus(m) {
  if (m.status === "incorrect") return "rejected";
  if (m.status === "approved" && m.approval === "auto") return "auto_approved";
  return m.status;
}

/** Needs a human: anything not fully approved, flagged or with a gap. The exceptions queue. */
export const needsReview = (d) => inScope(d) && lineStatus(d) !== "approved";

export const inScope = (d) => !["skipped", "mapped", "incomplete", "zero", "non_billable"].includes(d.status);
/** Marked non-billable in the BOQ: kept in it, never given components. */
export const nonBillable = (d) => d.status === "non_billable";
/** Skipped because its own unit or quantity is missing or invalid: never gets components. */
export const missingUnitQty = (d) => d.status === "incomplete";
/** Skipped because its quantity or unit is 0: not mapped, not reviewed, not a failure. */
export const zeroSkipped = (d) => d.status === "zero";

export function approvalText(d) {
  const ms = live(d);
  if (!ms.length) return "";
  const n = ms.filter((m) => m.status === "approved").length;
  return n === ms.length ? "" : `${n} of ${ms.length} approved`; // the status already says "Approved"
}
