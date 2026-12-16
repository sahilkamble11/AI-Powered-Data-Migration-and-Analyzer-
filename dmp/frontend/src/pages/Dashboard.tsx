import { useQuery } from "@tanstack/react-query";
import { Activity, CheckCircle2, Database, Loader2, PlusCircle, XCircle } from "lucide-react";
import { Link } from "react-router-dom";
import { PageHeader } from "@/components/Layout";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert, Button, Card, CardContent, CardHeader, CardTitle, Empty, Progress } from "@/components/ui";
import { api } from "@/lib/api";
import { fmtDate, fmtNum } from "@/lib/utils";

export default function Dashboard() {
  const q = useQuery({ queryKey: ["dashboard"], queryFn: api.dashboard, refetchInterval: 4000 });
  const d = q.data;
  const stats = [
    { label: "Connections", value: d?.connections_total, sub: d ? `${d.source_connections} source · ${d.destination_connections} Databricks` : "", icon: Database, tone: "text-primary" },
    { label: "Successful transfers", value: d?.successful, sub: d ? `${fmtNum(d.rows_written_total)} rows written` : "", icon: CheckCircle2, tone: "text-success" },
    { label: "Failed transfers", value: d?.failed, sub: "incl. partial failures", icon: XCircle, tone: "text-destructive" },
    { label: "Running now", value: d?.running, sub: "queued + running", icon: Loader2, tone: "text-warning" },
  ];
  return (
    <>
      <PageHeader title="Dashboard" description="Overview of your MySQL → Databricks transfers."
        actions={<Link to="/transfers/new"><Button><PlusCircle className="h-4 w-4" />New transfer</Button></Link>} />
      {q.error && <Alert variant="error">{(q.error as Error).message}</Alert>}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {stats.map((s) => (
          <Card key={s.label}><CardContent className="pt-5">
            <div className="flex items-center justify-between text-sm text-muted-foreground">{s.label}<s.icon className={`h-4 w-4 ${s.tone}`} /></div>
            <div className="mt-2 text-3xl font-semibold">{s.value ?? "—"}</div>
            <div className="mt-1 text-xs text-muted-foreground">{s.sub || "\u00a0"}</div>
          </CardContent></Card>))}
      </div>
      <Card className="mt-6">
        <CardHeader><CardTitle className="flex items-center gap-2"><Activity className="h-4 w-4" />Recent transfer activity</CardTitle></CardHeader>
        <CardContent>
          {d && d.recent.length === 0 && <Empty>No transfers yet. <Link className="text-primary underline" to="/transfers/new">Create your first transfer</Link>.</Empty>}
          <div className="divide-y">
            {d?.recent.map((j) => (
              <Link key={j.id} to={`/transfers/${j.id}`} className="flex items-center gap-4 py-3 hover:bg-accent/40 -mx-2 px-2 rounded-md">
                <div className="min-w-0 flex-1"><div className="truncate text-sm font-medium">{j.name}</div>
                  <div className="text-xs text-muted-foreground">{fmtDate(j.created_at)} · {j.source_name} → {j.destination_name}</div></div>
                <div className="hidden w-40 sm:block">{j.status === "running" && <Progress value={j.progress} />}</div>
                <div className="w-28 text-right text-xs text-muted-foreground">{fmtNum(j.rows_written)} rows</div>
                <StatusBadge status={j.status} />
              </Link>))}
          </div>
        </CardContent>
      </Card>
    </>
  );
}
