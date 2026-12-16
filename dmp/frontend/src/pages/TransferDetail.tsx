import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ShieldCheck, ShieldAlert, XOctagon } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { PageHeader } from "@/components/Layout";
import { StatusBadge, isActive } from "@/components/StatusBadge";
import { Alert, Badge, Button, Card, CardContent, CardHeader, CardTitle, Input, Progress, Spinner } from "@/components/ui";
import { api } from "@/lib/api";
import type { LogEntry, TableRun } from "@/lib/types";
import { cn, fmtDate, fmtDuration, fmtNum } from "@/lib/utils";

const Stat = ({ label, value }: { label: string; value: React.ReactNode }) => (
  <div><div className="text-xs text-muted-foreground">{label}</div><div className="mt-0.5 text-lg font-semibold">{value}</div></div>
);

function Table({ t }: { t: TableRun }) {
  return (
    <div className="space-y-2 py-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{t.source_database}.{t.source_table}</span><span className="text-muted-foreground">→</span>
        <span className="font-mono text-xs">{t.destination}</span><Badge variant="outline">{t.mode.replace("_", " ")}</Badge><StatusBadge status={t.status} />
        {t.verified === true && <Badge variant="success"><ShieldCheck className="h-3 w-3" />Verified</Badge>}
        {t.verified === false && <Badge variant="warning"><ShieldAlert className="h-3 w-3" />Verification mismatch</Badge>}
      </div>
      <Progress value={t.progress} />
      <div className="grid grid-cols-2 gap-3 text-xs sm:grid-cols-5">
        <div>Read: <b>{fmtNum(t.rows_read)}</b>{t.source_row_count != null && <> / {fmtNum(t.source_row_count)}</>}</div>
        <div>Written: <b>{fmtNum(t.rows_written)}</b></div>
        <div>Failed rows: <b className={t.failed_rows ? "text-destructive" : ""}>{fmtNum(t.failed_rows)}</b></div>
        <div>Batches: <b>{t.batches}</b></div>
        <div>Destination rows: <b>{fmtNum(t.dest_row_count_before)} → {fmtNum(t.dest_row_count_after)}</b></div>
      </div>
      {t.watermark_column && <div className="text-xs text-muted-foreground">Watermark <code>{t.watermark_column}</code>: {t.watermark_before ?? "none"} → <b>{t.watermark_after ?? "unchanged"}</b></div>}
      {t.verification_note && <div className="text-xs text-muted-foreground">{t.verification_note}</div>}
      {t.warnings.map((w, i) => <div key={i} className="text-xs text-warning">⚠ {w}</div>)}
      {t.error && <Alert variant="error">{t.error}</Alert>}
    </div>
  );
}

function Logs({ id, active }: { id: string; active: boolean }) {
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const last = useRef(0);
  const box = useRef<HTMLDivElement>(null);
  const [debug, setDebug] = useState(false);
  useEffect(() => {
    let stop = false;
    const tick = async () => {
      try {
        const r = await api.logs(id, last.current);
        if (r.items.length && !stop) { last.current = r.items[r.items.length - 1].id; setLogs((p) => [...p, ...r.items]); }
      } catch { /* transient */ }
    };
    tick();
    const h = active ? setInterval(tick, 1500) : undefined;
    if (!active) setTimeout(tick, 800);   // pick up final entries
    return () => { stop = true; h && clearInterval(h); };
  }, [id, active]);
  useEffect(() => { box.current && (box.current.scrollTop = box.current.scrollHeight); }, [logs]);
  const color: Record<string, string> = { ERROR: "text-red-400", WARNING: "text-amber-300", INFO: "text-slate-200", DEBUG: "text-slate-500" };
  return (
    <Card className="mt-6">
      <CardHeader className="flex-row items-center justify-between"><CardTitle>Logs</CardTitle>
        <label className="flex items-center gap-2 text-xs text-muted-foreground"><input type="checkbox" checked={debug} onChange={(e) => setDebug(e.target.checked)} />Show per-batch debug</label></CardHeader>
      <CardContent><div ref={box} className="h-72 overflow-y-auto rounded-md bg-slate-950 p-3 font-mono text-xs leading-relaxed">
        {logs.filter((l) => debug || l.level !== "DEBUG").map((l) => (
          <div key={l.id} className={cn(color[l.level])}><span className="text-slate-500">{new Date(l.ts).toLocaleTimeString()}</span> {l.table && <span className="text-sky-300">[{l.table}] </span>}{l.message}</div>))}
        {!logs.length && <span className="text-slate-500">No log entries yet…</span>}</div></CardContent>
    </Card>
  );
}

function MigrationIntelligence({ sessionId }: { sessionId: string }) {
  const [question, setQuestion] = useState("");
  const history = useQuery({ queryKey: ["migration-history", sessionId], queryFn: () => api.migrationHistory(sessionId) });
  const report = useQuery({ queryKey: ["migration-report", sessionId], queryFn: () => api.migrationReport(sessionId) });
  const ask = useMutation({
    mutationFn: () => api.migrationAssistant(sessionId, question),
    onSuccess: () => { setQuestion(""); history.refetch(); },
  });
  if (!sessionId) return null;
  return (
    <div className="mt-6 space-y-6">
      {report.data && (
        <Card><CardHeader><CardTitle>Final migration report</CardTitle></CardHeader>
          <CardContent className="grid gap-4 text-sm sm:grid-cols-4">
            <div><div className="text-xs text-muted-foreground">Tables processed</div><b>{report.data.tables_processed ?? "Unknown"}</b></div>
            <div><div className="text-xs text-muted-foreground">Rows extracted / loaded</div><b>{fmtNum(report.data.rows_extracted)} / {fmtNum(report.data.rows_loaded)}</b></div>
            <div><div className="text-xs text-muted-foreground">Rows rejected</div><b>{fmtNum(report.data.rows_rejected)}</b></div>
            <div><div className="text-xs text-muted-foreground">Unresolved high risks</div><b>{report.data.unresolved_risks?.length ?? 0}</b></div>
          </CardContent></Card>)}
      <Card><CardHeader><CardTitle>AI migration assistant</CardTitle></CardHeader>
        <CardContent className="space-y-3">
          <div className="max-h-64 space-y-2 overflow-y-auto rounded-lg border p-3">
            {history.data?.items.map((m) => (
              <div key={m.id} className={cn("rounded-md p-2 text-sm", m.role === "assistant" ? "bg-accent/50" : "border")}>
                <div className="mb-1 text-xs font-medium text-muted-foreground">{m.role === "assistant" ? "Migration assistant" : "You"}</div>{m.content}
              </div>))}
            {!history.data?.items.length && <div className="text-sm text-muted-foreground">Ask about this migration's risks, schema, plan, or report.</div>}
          </div>
          <div className="flex gap-2"><Input value={question} onChange={(e) => setQuestion(e.target.value)} placeholder="Why is this migration marked high risk?" onKeyDown={(e) => { if (e.key === "Enter" && question.trim()) ask.mutate(); }} />
            <Button disabled={!question.trim() || ask.isPending} onClick={() => ask.mutate()}>{ask.isPending ? <Spinner /> : "Ask"}</Button></div>
          {ask.error && <Alert variant="error">{ask.error.message}</Alert>}
        </CardContent></Card>
    </div>
  );
}

export default function TransferDetail() {
  const { id = "" } = useParams();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["job", id], queryFn: () => api.job(id), refetchInterval: (query) => (query.state.data && !isActive(query.state.data.status) ? false : 1500) });
  const cancel = useMutation({ mutationFn: () => api.cancel(id), onSuccess: () => qc.invalidateQueries({ queryKey: ["job", id] }) });
  const [, tick] = useState(0);
  const j = q.data;
  const active = !!j && isActive(j.status);
  useEffect(() => { if (!active) return; const h = setInterval(() => tick((x) => x + 1), 1000); return () => clearInterval(h); }, [active]);
  if (q.isLoading) return <Spinner />;
  if (q.error || !j) return <Alert variant="error">{(q.error as Error)?.message ?? "Transfer not found"}</Alert>;
  const live = j.started_at && active ? (Date.now() - new Date(j.started_at + (j.started_at.endsWith("Z") ? "" : "Z")).getTime()) / 1000 : j.duration_seconds;
  return (
    <>
      <Link to="/transfers" className="mb-3 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"><ArrowLeft className="h-3.5 w-3.5" />Transfer history</Link>
      <PageHeader title={j.name} description={`${j.source_name} → ${j.destination_name} · Job ${j.id}`}
        actions={<div className="flex items-center gap-3"><StatusBadge status={j.status} />
          {active && <Button variant="destructive" size="sm" disabled={cancel.isPending} onClick={() => confirm("Cancel this transfer? Tables already finalized stay loaded; the table being loaded is left unchanged.") && cancel.mutate()}><XOctagon className="h-4 w-4" />Cancel</Button>}</div>} />
      {cancel.error && <div className="mb-4"><Alert variant="error">{cancel.error.message}</Alert></div>}
      {j.status === "completed_with_warnings" && <div className="mb-4"><Alert variant="warning" title="Completed with warnings">Data was transferred but some checks need attention — see table details below.</Alert></div>}
      {j.status === "partial_failure" && <div className="mb-4"><Alert variant="warning" title="Partially failed">Some tables transferred and others failed. This is not a fully successful transfer.</Alert></div>}
      {j.error && <div className="mb-4"><Alert variant="error" title="Error">{j.error}</Alert></div>}
      <Card><CardContent className="space-y-4 pt-5">
        <div className="flex items-center gap-4"><Progress value={j.progress} className="h-3" /><span className="w-14 text-right text-sm font-semibold">{j.progress.toFixed(0)}%</span></div>
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-4 lg:grid-cols-7">
          <Stat label="Current table" value={<span className="text-sm">{j.current_table ?? "—"}</span>} />
          <Stat label="Tables done" value={`${j.finished_tables} / ${j.total_tables}`} />
          <Stat label="Rows processed" value={fmtNum(j.rows_read)} />
          <Stat label="Rows written" value={fmtNum(j.rows_written)} />
          <Stat label="Failed rows" value={<span className={j.failed_rows ? "text-destructive" : ""}>{fmtNum(j.failed_rows)}</span>} />
          <Stat label="Started" value={<span className="text-sm">{fmtDate(j.started_at)}</span>} />
          <Stat label="Duration" value={fmtDuration(live)} />
        </div></CardContent></Card>
      <Card className="mt-6"><CardHeader><CardTitle>Tables</CardTitle></CardHeader>
        <CardContent><div className="divide-y">{j.tables?.map((t) => <Table key={t.id} t={t} />)}</div></CardContent></Card>
      {j.config?.migration_session_id && <MigrationIntelligence sessionId={j.config.migration_session_id} />}
      <Logs id={id} active={active} />
    </>
  );
}
