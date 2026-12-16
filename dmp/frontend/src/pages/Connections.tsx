import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Database, PlugZap, Plus, Trash2, XCircle } from "lucide-react";
import { useState } from "react";
import { DatabricksForm, MySQLForm } from "@/components/ConnectionForms";
import { PageHeader } from "@/components/Layout";
import { Alert, Badge, Button, Card, CardContent, CardDescription, CardHeader, CardTitle, Dialog, Empty, Spinner } from "@/components/ui";
import { api } from "@/lib/api";
import type { Connection } from "@/lib/types";
import { fmtDate } from "@/lib/utils";

function ConnectionRow({ c }: { c: Connection }) {
  const qc = useQueryClient();
  const test = useMutation({ mutationFn: () => api.testSaved(c.id), onSettled: () => qc.invalidateQueries({ queryKey: ["connections"] }) });
  const del = useMutation({ mutationFn: () => api.deleteConnection(c.id), onSuccess: () => qc.invalidateQueries({ queryKey: ["connections"] }) });
  const cfg = c.config;
  const detail = c.type === "mysql" ? `${cfg.username}@${cfg.host}:${cfg.port}` : cfg.workspace_url;
  const msg = test.data?.message ?? (test.error as Error | null)?.message ?? c.last_test_message;
  const ok = test.data ? test.data.ok : test.error ? false : c.last_test_ok;
  return (
    <div className="flex flex-wrap items-center gap-3 py-3">
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2 text-sm font-medium">{c.name}
          {ok === true && <Badge variant="success"><CheckCircle2 className="h-3 w-3" />Connected</Badge>}
          {ok === false && <Badge variant="destructive"><XCircle className="h-3 w-3" />Failed</Badge>}
          {c.type === "databricks" && <Badge variant="outline">{cfg.staging_volume ? "Volume staging" : "INSERT staging"}</Badge>}</div>
        <div className="truncate text-xs text-muted-foreground">{detail} · added {fmtDate(c.created_at)}</div>
        {msg && <div className={`mt-1 text-xs ${ok === false ? "text-destructive" : "text-muted-foreground"}`}>{msg}</div>}
      </div>
      <Button size="sm" variant="outline" onClick={() => test.mutate()} disabled={test.isPending}>{test.isPending ? <Spinner /> : <PlugZap className="h-3.5 w-3.5" />}Test</Button>
      <Button size="sm" variant="ghost" onClick={() => confirm(`Delete connection "${c.name}"?`) && del.mutate()} disabled={del.isPending}><Trash2 className="h-3.5 w-3.5 text-destructive" /></Button>
      {del.error && <div className="w-full"><Alert variant="error">{del.error.message}</Alert></div>}
    </div>
  );
}

function Section({ role, title, description, type }: { role: "source" | "destination"; title: string; description: string; type: "mysql" | "databricks" }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const q = useQuery({ queryKey: ["connections", role], queryFn: () => api.connections(role) });
  return (
    <Card>
      <CardHeader className="flex-row items-start justify-between"><div><CardTitle className="flex items-center gap-2"><Database className="h-4 w-4" />{title}</CardTitle><CardDescription>{description}</CardDescription></div>
        <Button size="sm" onClick={() => setOpen(true)}><Plus className="h-4 w-4" />Add connection</Button></CardHeader>
      <CardContent>
        {q.isLoading && <Spinner />}
        {q.error && <Alert variant="error">{(q.error as Error).message}</Alert>}
        {q.data?.length === 0 && <Empty>No {role} connections yet.</Empty>}
        <div className="divide-y">{q.data?.map((c) => <ConnectionRow key={c.id} c={c} />)}</div>
      </CardContent>
      <Dialog open={open} onClose={() => setOpen(false)} title={type === "mysql" ? "New MySQL connection" : "New Databricks connection"} wide>
        {type === "mysql" ? <MySQLForm onSaved={() => { setOpen(false); qc.invalidateQueries({ queryKey: ["connections"] }); }} />
          : <DatabricksForm onSaved={() => { setOpen(false); qc.invalidateQueries({ queryKey: ["connections"] }); }} />}
      </Dialog>
    </Card>
  );
}

export default function Connections() {
  return (
    <>
      <PageHeader title="Connections" description="Credentials are encrypted at rest and never returned by the API." />
      <div className="space-y-6">
        <Section role="source" type="mysql" title="Source connections" description="MySQL is the first available source connector." />
        <Section role="destination" type="databricks" title="Databricks destination connections" description="SQL warehouse + personal access token." />
      </div>
    </>
  );
}
