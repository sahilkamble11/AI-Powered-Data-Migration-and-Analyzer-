import { CheckCircle2, CircleAlert, CircleSlash, Clock, Loader2, TriangleAlert } from "lucide-react";
import { Badge } from "./ui";

const map: Record<string, { label: string; variant: any; icon: any; spin?: boolean }> = {
  queued: { label: "Queued", variant: "secondary", icon: Clock },
  pending: { label: "Pending", variant: "secondary", icon: Clock },
  running: { label: "Running", variant: "default", icon: Loader2, spin: true },
  succeeded: { label: "Succeeded", variant: "success", icon: CheckCircle2 },
  completed_with_warnings: { label: "Completed with warnings", variant: "warning", icon: TriangleAlert },
  partial_failure: { label: "Partially failed", variant: "warning", icon: TriangleAlert },
  failed: { label: "Failed", variant: "destructive", icon: CircleAlert },
  cancelled: { label: "Cancelled", variant: "secondary", icon: CircleSlash },
};
export function StatusBadge({ status }: { status: string }) {
  const m = map[status] ?? { label: status, variant: "secondary", icon: Clock };
  const I = m.icon;
  return <Badge variant={m.variant}><I className={`h-3 w-3 ${m.spin ? "animate-spin" : ""}`} />{m.label}</Badge>;
}
export const isActive = (s: string) => s === "queued" || s === "running";
