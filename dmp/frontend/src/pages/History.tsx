import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { PageHeader } from "@/components/Layout";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert, Card, Empty, Select, Spinner } from "@/components/ui";
import { api } from "@/lib/api";
import { fmtDate, fmtDuration, fmtNum } from "@/lib/utils";

export default function History() {
  const [status, setStatus] = useState("");
  const q = useQuery({ queryKey: ["jobs", status], queryFn: () => api.jobs(status || undefined), refetchInterval: 4000 });
  return (
    <>
      <PageHeader title="Transfer history" description="Every transfer is saved with its statistics and logs."
        actions={<Select className="w-52" value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">All statuses</option>
          {["running", "succeeded", "completed_with_warnings", "partial_failure", "failed", "cancelled"].map((s) => <option key={s} value={s}>{s.replace(/_/g, " ")}</option>)}</Select>} />
      {q.isLoading && <Spinner />}
      {q.error && <Alert variant="error">{(q.error as Error).message}</Alert>}
      {q.data?.items.length === 0 && <Empty>No transfers found.</Empty>}
      {!!q.data?.items.length && (
        <Card className="overflow-x-auto"><table className="w-full text-sm">
          <thead className="border-b text-left text-xs uppercase text-muted-foreground"><tr>
            {["Transfer", "Started", "Duration", "Tables", "Rows written", "Failed rows", "Status"].map((h) => <th key={h} className="px-4 py-3 font-medium">{h}</th>)}</tr></thead>
          <tbody className="divide-y">{q.data.items.map((j) => (
            <tr key={j.id} className="hover:bg-accent/40">
              <td className="px-4 py-3"><Link to={`/transfers/${j.id}`} className="font-medium text-primary hover:underline">{j.name}</Link>
                <div className="font-mono text-[11px] text-muted-foreground">{j.id}</div></td>
              <td className="px-4 py-3 text-muted-foreground">{fmtDate(j.started_at ?? j.created_at)}</td>
              <td className="px-4 py-3">{fmtDuration(j.duration_seconds)}</td>
              <td className="px-4 py-3">{j.completed_tables}/{j.total_tables}{j.failed_tables ? <span className="text-destructive"> ({j.failed_tables} failed)</span> : null}</td>
              <td className="px-4 py-3">{fmtNum(j.rows_written)}</td>
              <td className="px-4 py-3">{fmtNum(j.failed_rows)}</td>
              <td className="px-4 py-3"><StatusBadge status={j.status} /></td></tr>))}</tbody></table></Card>)}
    </>
  );
}
