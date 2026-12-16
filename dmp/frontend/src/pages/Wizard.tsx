import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowLeft, ArrowRight, Check, ChevronDown, ChevronRight, Database, Play, Plus } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { DatabricksForm, MySQLForm } from "@/components/ConnectionForms";
import { PageHeader } from "@/components/Layout";
import { Alert, Badge, Button, Card, CardContent, CardDescription, CardHeader, CardTitle, Checkbox, Dialog, Empty, Field, Input, Select, Spinner } from "@/components/ui";
import { api } from "@/lib/api";
import type { Connection, Mode, TableSchema, TableSpec, TransferRequest } from "@/lib/types";
import { cn, fmtBytes, fmtNum, sanitizeName } from "@/lib/utils";

const STEPS = ["Source", "Tables", "Databricks", "Transfer", "Review"];
const MODES: { id: Mode; title: string; desc: string }[] = [
  { id: "full_load", title: "Full Load", desc: "One-time copy of all rows into a new or empty table." },
  { id: "append", title: "Append", desc: "Add rows to an existing table without removing anything." },
  { id: "overwrite", title: "Overwrite", desc: "Atomically replace the destination table's data." },
  { id: "incremental", title: "Incremental", desc: "Only rows newer than the last successful watermark." },
  { id: "merge", title: "Merge / Upsert", desc: "Update matching rows and insert new ones using a key." },
];
interface TCfg { dest_table: string; mode: Mode; incremental_column: string; incremental_write: "append" | "merge" }

function ConnPicker({ role, value, onChange, form }: { role: "source" | "destination"; value: string; onChange: (id: string) => void; form: (done: (c: Connection) => void) => React.ReactNode }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const q = useQuery({ queryKey: ["connections", role], queryFn: () => api.connections(role) });
  return (
    <div className="space-y-3">
      {q.isLoading && <Spinner />}
      {q.data?.length === 0 && <Empty>No {role} connections yet — create one to continue.</Empty>}
      <div className="grid gap-2 sm:grid-cols-2">
        {q.data?.map((c) => (
          <button key={c.id} onClick={() => onChange(c.id)} className={cn("rounded-lg border bg-card p-3 text-left transition-colors hover:bg-accent/50", value === c.id && "border-primary ring-2 ring-primary/30")}>
            <div className="flex items-center justify-between text-sm font-medium">{c.name}{value === c.id && <Check className="h-4 w-4 text-primary" />}</div>
            <div className="truncate text-xs text-muted-foreground">{c.type === "mysql" ? `${c.config.username}@${c.config.host}:${c.config.port}` : c.config.workspace_url}</div>
          </button>))}
      </div>
      <Button variant="outline" size="sm" onClick={() => setOpen(true)}><Plus className="h-4 w-4" />New connection</Button>
      <Dialog open={open} onClose={() => setOpen(false)} title={role === "source" ? "New MySQL connection" : "New Databricks connection"} wide>
        {form((c) => { setOpen(false); qc.invalidateQueries({ queryKey: ["connections"] }); onChange(c.id); })}</Dialog>
    </div>
  );
}

function SchemaPanel({ schema, excluded, toggle }: { schema?: TableSchema; excluded: Set<string>; toggle: (c: string) => void }) {
  if (!schema) return <div className="p-3"><Spinner /></div>;
  return (
    <div className="overflow-x-auto bg-muted/40 p-3">
      <table className="w-full text-xs"><thead className="text-left text-muted-foreground"><tr><th className="w-8 py-1" /><th>Column</th><th>MySQL type</th><th>→ Databricks</th><th>Keys</th><th>Notes</th></tr></thead>
        <tbody className="divide-y">{schema.columns.map((c) => (
          <tr key={c.name} className={cn(c.unsupported && "text-destructive")}>
            <td className="py-1.5"><Checkbox checked={!excluded.has(c.name)} onChange={() => toggle(c.name)} /></td>
            <td className="font-mono">{c.name}</td><td className="font-mono">{c.source_type}{!c.nullable && " NOT NULL"}</td>
            <td className="font-mono">{c.databricks_type ?? "unsupported"}</td>
            <td>{c.is_primary_key && <Badge>PK</Badge>} {c.is_unique && <Badge variant="secondary">unique</Badge>}</td>
            <td className={cn("max-w-xs", c.warning && "text-warning")}>{c.note}</td></tr>))}</tbody></table>
      {schema.columns.some((c) => c.unsupported) && <p className="mt-2 text-xs text-destructive">Unsupported columns must be unchecked before transferring.</p>}
    </div>
  );
}

export default function Wizard() {
  const nav = useNavigate();
  const [step, setStep] = useState(0);
  const [srcId, setSrcId] = useState("");
  const [db, setDb] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [excluded, setExcluded] = useState<Record<string, Set<string>>>({});
  const [expanded, setExpanded] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [dstId, setDstId] = useState("");
  const [catalog, setCatalog] = useState("");
  const [schema, setSchema] = useState("");
  const [defMode, setDefMode] = useState<Mode>("full_load");
  const [cfg, setCfg] = useState<Record<string, TCfg>>({});
  const [opts, setOpts] = useState({ batch_size: 10000, on_conversion_error: "fail" as "fail" | "skip", continue_on_error: true });
  const [name, setName] = useState("");
  const [migrationSession, setMigrationSession] = useState<any>(null);

  const dbs = useQuery({ queryKey: ["dbs", srcId], queryFn: () => api.databases(srcId), enabled: !!srcId && step === 1 });
  const tables = useQuery({ queryKey: ["tables", srcId, db], queryFn: () => api.tables(srcId, db), enabled: !!srcId && !!db });
  const schemaQs = useQueries({ queries: selected.concat(expanded && !selected.includes(expanded) ? [expanded] : []).map((t) => ({
    queryKey: ["schema", srcId, db, t], queryFn: () => api.tableSchema(srcId, db, t), staleTime: 60_000 })) });
  const schemas = useMemo(() => {
    const m: Record<string, TableSchema> = {};
    schemaQs.forEach((q) => q.data && (m[q.data.table] = q.data));
    return m;
  }, [schemaQs.map((q) => q.dataUpdatedAt).join()]); // eslint-disable-line react-hooks/exhaustive-deps

  const cats = useQuery({ queryKey: ["cats", dstId], queryFn: () => api.catalogs(dstId), enabled: !!dstId && step === 2 });
  const schs = useQuery({ queryKey: ["schs", dstId, catalog], queryFn: () => api.schemas(dstId, catalog), enabled: !!dstId && !!catalog });
  const dtabs = useQuery({ queryKey: ["dtabs", dstId, catalog, schema], queryFn: () => api.destTables(dstId, catalog, schema), enabled: !!dstId && !!catalog && !!schema });

  // keep per-table config in sync with the selection
  useEffect(() => {
    setCfg((p) => {
      const n = { ...p };
      selected.forEach((t) => { if (!n[t]) n[t] = { dest_table: sanitizeName(t), mode: defMode, incremental_column: "", incremental_write: "append" }; });
      return n;
    });
  }, [selected, defMode]);

  const toggleTable = (t: string) => setSelected((s) => (s.includes(t) ? s.filter((x) => x !== t) : [...s, t]));
  const toggleCol = (t: string, c: string) => setExcluded((p) => { const s = new Set(p[t] ?? []); s.has(c) ? s.delete(c) : s.add(c); return { ...p, [t]: s }; });
  const applyDefault = (m: Mode) => { setDefMode(m); setCfg((p) => Object.fromEntries(Object.entries(p).map(([k, v]) => [k, { ...v, mode: m }]))); };

  const request = (): TransferRequest => ({
    name: name || undefined, source_connection_id: srcId, destination_connection_id: dstId, source_database: db,
    destination: { catalog, schema },
    tables: selected.map((t): TableSpec => {
      const c = cfg[t]; const ex = excluded[t]; const s = schemas[t];
      const inc = c.mode === "incremental";
      return {
        source_table: t, dest_table: c.dest_table || undefined, mode: c.mode,
        columns: ex?.size && s ? s.columns.map((x) => x.name).filter((x) => !ex.has(x)) : null,
        incremental_column: inc ? c.incremental_column || null : null, incremental_write: inc ? c.incremental_write : "append",
      };
    }),
    options: opts,
  });

  const needsUnsupported = selected.filter((t) => schemas[t]?.columns.some((c) => c.unsupported && !excluded[t]?.has(c.name)));
  const incompleteInc = selected.filter((t) => cfg[t]?.mode === "incremental" && !cfg[t].incremental_column);
  const canNext = [!!srcId, !!db && selected.length > 0 && needsUnsupported.length === 0, !!dstId && !!catalog && !!schema && selected.every((t) => cfg[t]?.dest_table),
    incompleteInc.length === 0, true][step];

  const reqJson = step === 4 ? JSON.stringify(request()) : "";
  const plan = useQuery({ queryKey: ["plan", reqJson], queryFn: () => api.validate(JSON.parse(reqJson)), enabled: step === 4, staleTime: 0, gcTime: 0 });
  const createAssessment = useMutation({
    mutationFn: async () => {
      const ms = await api.createMigrationSession(request());
      return api.assessMigration(ms.id);
    },
    onSuccess: (ms) => setMigrationSession(ms),
  });
  const approveAssessment = useMutation({
    mutationFn: () => api.approveMigration(migrationSession.id),
    onSuccess: (ms) => setMigrationSession(ms),
  });
  const decideRecommendation = useMutation({
    mutationFn: ({ index, decision, note }: { index: number; decision: "accepted" | "rejected" | "modified"; note?: string }) =>
      api.decideRecommendation(migrationSession.id, index, decision, note),
    onSuccess: (ms) => setMigrationSession(ms),
  });
  const aiStatus = useQuery({ queryKey: ["migration-ai-status"], queryFn: () => api.aiStatus(), staleTime: 30_000 });

  useEffect(() => {
    if (step === 4 && plan.data?.valid && !migrationSession && !createAssessment.isPending && !createAssessment.isSuccess) {
      createAssessment.mutate();
    }
  }, [step, plan.data?.valid, migrationSession, createAssessment.isPending, createAssessment.isSuccess]);
  const start = useMutation({
    mutationFn: () => api.start({ ...request(), migration_session_id: migrationSession?.id }),
    onSuccess: (j) => nav(`/transfers/${j.id}`),
  });
  const [openPlan, setOpenPlan] = useState<string | null>(null);

  const shown = (tables.data?.tables ?? []).filter((t) => t.name.toLowerCase().includes(search.toLowerCase()));
  const allShown = shown.length > 0 && shown.every((t) => selected.includes(t.name));

  return (
    <>
      <PageHeader title="New transfer" description="MySQL → Databricks" />
      <ol className="mb-6 flex flex-wrap items-center gap-2 text-sm">
        {STEPS.map((s, i) => (
          <li key={s} className="flex items-center gap-2">
            <span className={cn("flex h-6 w-6 items-center justify-center rounded-full border text-xs font-medium", i < step && "border-primary bg-primary text-primary-foreground", i === step && "border-primary text-primary")}>{i < step ? <Check className="h-3.5 w-3.5" /> : i + 1}</span>
            <span className={cn(i === step ? "font-medium" : "text-muted-foreground")}>{s}</span>{i < STEPS.length - 1 && <ChevronRight className="h-4 w-4 text-muted-foreground" />}
          </li>))}
      </ol>

      {step === 0 && (
        <Card><CardHeader><CardTitle>Select source</CardTitle><CardDescription>Choose a source connector and a saved connection.</CardDescription></CardHeader>
          <CardContent className="space-y-5">
            <div className="grid gap-3 sm:grid-cols-3"><div className="flex items-center gap-3 rounded-lg border-2 border-primary bg-accent/50 p-4"><Database className="h-5 w-5 text-primary" /><div><div className="font-medium">MySQL</div><div className="text-xs text-muted-foreground">Available</div></div><Check className="ml-auto h-4 w-4 text-primary" /></div></div>
            <ConnPicker role="source" value={srcId} onChange={(id) => { setSrcId(id); setDb(""); setSelected([]); }} form={(done) => <MySQLForm onSaved={done} />} />
          </CardContent></Card>)}

      {step === 1 && (
        <Card><CardHeader><CardTitle>Select database and tables</CardTitle></CardHeader>
          <CardContent className="space-y-4">
            {dbs.error && <Alert variant="error">{(dbs.error as Error).message}</Alert>}
            <div className="max-w-sm"><Field label="Database"><Select value={db} onChange={(e) => { setDb(e.target.value); setSelected([]); setExpanded(null); }}>
              <option value="">{dbs.isLoading ? "Loading…" : "Select a database"}</option>{dbs.data?.databases.map((d) => <option key={d}>{d}</option>)}</Select></Field></div>
            {db && tables.isLoading && <Spinner />}
            {tables.error && <Alert variant="error">{(tables.error as Error).message}</Alert>}
            {tables.data && (
              <>
                <div className="flex items-center gap-3"><Input className="max-w-xs" placeholder="Filter tables…" value={search} onChange={(e) => setSearch(e.target.value)} />
                  <Button variant="outline" size="sm" onClick={() => setSelected((s) => allShown ? s.filter((x) => !shown.some((t) => t.name === x)) : Array.from(new Set([...s, ...shown.map((t) => t.name)])))}>{allShown ? "Deselect" : "Select"} all shown</Button>
                  <span className="text-sm text-muted-foreground">{selected.length} selected</span></div>
                {tables.data.tables.length === 0 && <Empty>This database has no tables.</Empty>}
                <div className="divide-y rounded-lg border">
                  {shown.map((t) => (
                    <div key={t.name}>
                      <div className="flex items-center gap-3 px-3 py-2.5">
                        <Checkbox checked={selected.includes(t.name)} onChange={() => toggleTable(t.name)} />
                        <button className="flex flex-1 items-center gap-1.5 text-left text-sm font-medium" onClick={() => setExpanded(expanded === t.name ? null : t.name)}>
                          {expanded === t.name ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}{t.name}</button>
                        <span className="text-xs text-muted-foreground">≈ {fmtNum(t.approx_rows)} rows · {fmtBytes(t.size_bytes)}</span>
                        {schemas[t.name]?.primary_key.length ? <Badge>PK: {schemas[t.name].primary_key.join(", ")}</Badge> : null}
                      </div>
                      {expanded === t.name && <SchemaPanel schema={schemas[t.name]} excluded={excluded[t.name] ?? new Set()} toggle={(c) => toggleCol(t.name, c)} />}
                    </div>))}
                </div>
                <p className="text-xs text-muted-foreground">Row counts are MySQL's approximate statistics; exact counts are verified during the transfer. Expand a table to inspect columns, keys, and the Databricks type each column maps to.</p>
                {needsUnsupported.length > 0 && <Alert variant="error">Unsupported column types in: {needsUnsupported.join(", ")}. Expand the table and uncheck those columns.</Alert>}
              </>)}
          </CardContent></Card>)}

      {step === 2 && (
        <Card><CardHeader><CardTitle>Configure Databricks destination</CardTitle></CardHeader>
          <CardContent className="space-y-5">
            <ConnPicker role="destination" value={dstId} onChange={(id) => { setDstId(id); setCatalog(""); setSchema(""); }} form={(done) => <DatabricksForm onSaved={done} />} />
            {dstId && (<div className="grid max-w-2xl gap-3 sm:grid-cols-2">
              <Field label="Catalog"><Select value={catalog} onChange={(e) => { setCatalog(e.target.value); setSchema(""); }}><option value="">{cats.isLoading ? "Loading…" : "Select catalog"}</option>{cats.data?.catalogs.map((c) => <option key={c}>{c}</option>)}</Select></Field>
              <Field label="Schema"><Select value={schema} onChange={(e) => setSchema(e.target.value)} disabled={!catalog}><option value="">{schs.isLoading ? "Loading…" : "Select schema"}</option>{schs.data?.schemas.map((c) => <option key={c}>{c}</option>)}</Select></Field></div>)}
            {(cats.error || schs.error || dtabs.error) && <Alert variant="error">{((cats.error || schs.error || dtabs.error) as Error).message}</Alert>}
            {schema && (
              <div><div className="mb-2 text-sm font-medium">Destination tables</div>
                {dtabs.isLoading ? <Spinner /> : (
                  <div className="divide-y rounded-lg border">
                    {selected.map((t) => {
                      const c = cfg[t]; const exists = !!c && !!dtabs.data?.tables.some((x) => x.toLowerCase() === c.dest_table.toLowerCase());
                      return (<div key={t} className="flex flex-wrap items-center gap-3 px-3 py-2.5 text-sm">
                        <span className="w-44 truncate font-medium">{t}</span><ArrowRight className="h-4 w-4 text-muted-foreground" />
                        <Input className="max-w-xs font-mono" list="dtabs" value={c?.dest_table ?? ""} onChange={(e) => setCfg((p) => ({ ...p, [t]: { ...p[t], dest_table: e.target.value } }))} />
                        {exists ? <Badge variant="warning">existing table</Badge> : <Badge variant="success">new table will be created</Badge>}</div>);
                    })}
                  </div>)}
                <datalist id="dtabs">{dtabs.data?.tables.map((t) => <option key={t} value={t} />)}</datalist></div>)}
          </CardContent></Card>)}

      {step === 3 && (
        <div className="space-y-6">
          <Card><CardHeader><CardTitle>Transfer mode</CardTitle><CardDescription>Applies to all tables; override per table below.</CardDescription></CardHeader>
            <CardContent><div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
              {MODES.map((m) => (<button key={m.id} onClick={() => applyDefault(m.id)} className={cn("rounded-lg border bg-card p-3 text-left hover:bg-accent/50", defMode === m.id && "border-primary ring-2 ring-primary/30")}>
                <div className="text-sm font-semibold">{m.title}</div><div className="mt-1 text-xs text-muted-foreground">{m.desc}</div></button>))}</div></CardContent></Card>
          <Card><CardHeader><CardTitle>Per-table settings</CardTitle></CardHeader>
            <CardContent className="divide-y">
              {selected.map((t) => {
                const c = cfg[t]; const s = schemas[t]; if (!c) return null;
                const keys = s ? (s.primary_key.length ? s.primary_key : s.unique_keys[0] ?? []) : [];
                const wmCols = s?.columns.filter((x) => x.can_be_watermark) ?? [];
                const mergeOk = keys.length > 0, incOk = wmCols.length > 0;
                const set = (p: Partial<TCfg>) => setCfg((x) => ({ ...x, [t]: { ...x[t], ...p } }));
                const needKeys = c.mode === "merge" || (c.mode === "incremental" && c.incremental_write === "merge");
                return (
                  <div key={t} className="space-y-3 py-4">
                    <div className="flex flex-wrap items-center gap-3"><span className="w-44 truncate text-sm font-medium">{t}</span>
                      <Select className="w-56" value={c.mode} onChange={(e) => set({ mode: e.target.value as Mode })}>
                        {MODES.map((m) => <option key={m.id} value={m.id} disabled={(m.id === "merge" && !mergeOk) || (m.id === "incremental" && !incOk)}>
                          {m.title}{m.id === "merge" && !mergeOk ? " (needs PK/unique key)" : ""}{m.id === "incremental" && !incOk ? " (no suitable column)" : ""}</option>)}</Select></div>
                    {c.mode === "incremental" && (
                      <div className="grid max-w-2xl gap-3 sm:grid-cols-2 pl-0 sm:pl-[11.5rem]">
                        <Field label="Watermark column" hint="Integer, decimal, date or timestamp that only grows."><Select value={c.incremental_column} onChange={(e) => set({ incremental_column: e.target.value })}>
                          <option value="">Select column…</option>{wmCols.map((x) => <option key={x.name} value={x.name}>{x.name} ({x.source_type})</option>)}</Select></Field>
                        <Field label="Write strategy" hint="Merge also updates changed rows."><Select value={c.incremental_write} onChange={(e) => set({ incremental_write: e.target.value as "append" | "merge" })}>
                          <option value="append">Append new rows</option><option value="merge" disabled={!mergeOk}>Merge (upsert by key)</option></Select></Field></div>)}
                    {needKeys && mergeOk && <div className="text-xs text-muted-foreground sm:pl-[11.5rem]">Merge key: {keys.map((k) => <Badge key={k} className="mr-1">{k}</Badge>)}</div>}
                    {c.mode === "incremental" && <div className="text-xs text-muted-foreground sm:pl-[11.5rem]">Not CDC: only rows with a watermark value greater than the last successful run are read; the watermark advances only after the load completes.</div>}
                  </div>);
              })}</CardContent></Card>
          <Card><CardHeader><CardTitle>Options</CardTitle></CardHeader>
            <CardContent className="grid max-w-3xl gap-4 sm:grid-cols-3">
              <Field label="Batch size (rows)" hint="Rows read and loaded per batch."><Input type="number" min={1} max={500000} value={opts.batch_size} onChange={(e) => setOpts({ ...opts, batch_size: Math.max(1, Math.min(500000, Number(e.target.value) || 1)) })} /></Field>
              <Field label="On conversion error" hint="e.g. MySQL zero-dates like 0000-00-00."><Select value={opts.on_conversion_error} onChange={(e) => setOpts({ ...opts, on_conversion_error: e.target.value as "fail" | "skip" })}>
                <option value="fail">Fail the table</option><option value="skip">Skip bad rows (counted & logged)</option></Select></Field>
              <Field label="If a table fails"><Select value={String(opts.continue_on_error)} onChange={(e) => setOpts({ ...opts, continue_on_error: e.target.value === "true" })}>
                <option value="true">Continue with other tables</option><option value="false">Stop the transfer</option></Select></Field></CardContent></Card>
        </div>)}

      {step === 4 && (
        <div className="space-y-6">
          <Card><CardHeader><CardTitle>Review</CardTitle></CardHeader><CardContent className="space-y-4">
            <div className="grid gap-4 text-sm sm:grid-cols-2">
              <div><div className="text-xs text-muted-foreground">Source</div><div className="font-medium">MySQL · database <code>{db}</code></div></div>
              <div><div className="text-xs text-muted-foreground">Destination</div><div className="font-medium">Databricks · <code>{catalog}.{schema}</code></div></div>
              <div><div className="text-xs text-muted-foreground">Batch size</div><div>{fmtNum(opts.batch_size)} rows · conversion errors: {opts.on_conversion_error} · {opts.continue_on_error ? "continue" : "stop"} on table failure</div></div>
            </div>
            <div className="max-w-md"><Field label="Transfer name (optional)"><Input value={name} onChange={(e) => setName(e.target.value)} placeholder={`${db} → ${catalog}.${schema}`} /></Field></div></CardContent></Card>
          {plan.isLoading && <div className="flex items-center gap-2 text-sm text-muted-foreground"><Spinner />Validating against MySQL and Databricks…</div>}
          {plan.error && <Alert variant="error" title="Validation could not run">{(plan.error as Error).message}</Alert>}
          {plan.data && (
            <Card><CardHeader><CardTitle>Validated plan</CardTitle><CardDescription>Checked against the live source and destination.</CardDescription></CardHeader>
              <CardContent className="divide-y">{plan.data.tables.map((p) => (
                <div key={p.source_table} className="space-y-2 py-3">
                  <div className="flex flex-wrap items-center gap-2 text-sm"><b>{p.source_table}</b><ArrowRight className="h-4 w-4 text-muted-foreground" /><code className="text-xs">{p.destination}</code>
                    <Badge variant="outline">{p.mode.replace("_", " ")}</Badge>{p.dest_exists ? <Badge variant="warning">existing · {fmtNum(p.dest_rows)} rows</Badge> : <Badge variant="success">new table</Badge>}
                    {p.merge_keys.length > 0 && <Badge>key: {p.merge_keys.join(", ")}</Badge>}{p.watermark_column && <Badge>watermark: {p.watermark_column}</Badge>}
                    <button className="ml-auto text-xs text-primary hover:underline" onClick={() => setOpenPlan(openPlan === p.source_table ? null : p.source_table)}>{openPlan === p.source_table ? "Hide" : "Show"} {p.columns.length} columns</button></div>
                  {p.errors.map((e, i) => <Alert key={i} variant="error">{e}</Alert>)}
                  {p.warnings.map((w, i) => <div key={i} className="flex gap-1.5 text-xs text-warning"><AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />{w}</div>)}
                  {openPlan === p.source_table && <div className="grid gap-x-6 gap-y-0.5 text-xs sm:grid-cols-2 lg:grid-cols-3">{p.columns.map((c) => <div key={c.name} className="font-mono">{c.source}{c.source !== c.name && ` → ${c.name}`}: <span className="text-primary">{c.databricks_type}</span></div>)}</div>}
                </div>))}</CardContent></Card>)}
          {plan.data?.valid && (
            <Card>
              <CardHeader><CardTitle>AI Recommendations</CardTitle><CardDescription>Automatic recommendations based on live schema analysis, data profiling, risks, and migration mode.</CardDescription></CardHeader>
              <CardContent className="space-y-4">
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <Badge variant={aiStatus.data?.configured ? "success" : "warning"}>
                    Ollama: {aiStatus.data?.configured ? "available" : aiStatus.data?.message ?? "checking"}
                  </Badge>
                  {migrationSession?.recommendations?.model && <Badge variant="outline">Model: {migrationSession.recommendations.model}</Badge>}
                </div>
                {!migrationSession && (
                  <div className="flex items-center gap-2 text-sm text-muted-foreground">
                    {createAssessment.isPending ? <><Spinner />Running schema, profiling, risk, planning, and Ollama analysis…</> : "Preparing migration assessment…"}
                  </div>
                )}
                {createAssessment.error && <Alert variant="error">{createAssessment.error.message}</Alert>}
                {migrationSession && (
                  <>
                    <div className="grid gap-3 text-sm sm:grid-cols-4">
                      <div><div className="text-xs text-muted-foreground">Selected tables</div><b>{migrationSession.plan?.tables?.length ?? 0}</b></div>
                      <div><div className="text-xs text-muted-foreground">Critical risks</div><b className="text-destructive">{migrationSession.risks?.filter((r: any) => r.severity === "Critical").length ?? 0}</b></div>
                      <div><div className="text-xs text-muted-foreground">Complexity</div><b>{migrationSession.plan?.estimated_complexity ?? "Unknown"}</b></div>
                      <div><div className="text-xs text-muted-foreground">Status</div><Badge variant={migrationSession.approved ? "success" : "warning"}>{migrationSession.approved ? "Approved" : "Awaiting approval"}</Badge></div>
                    </div>
                    {migrationSession.recommendations?.summary && (
                      <Alert
                        variant={migrationSession.recommendations.source === "ollama" ? "success" : "warning"}
                        title={migrationSession.recommendations.source === "ollama" ? "Ollama recommendation summary" : "AI unavailable"}
                      >
                        {migrationSession.recommendations.summary}
                      </Alert>
                    )}
                    {migrationSession.recommendations?.items?.length > 0 ? (
                      <div className="space-y-3">
                        {migrationSession.recommendations.items.map((item: any, index: number) => {
                          const decision = migrationSession.recommendations.item_decisions?.[String(index)]?.decision;
                          return (
                            <div key={`${item.title}-${index}`} className="rounded-lg border p-4">
                              <div className="flex flex-wrap items-start gap-2">
                                <div className="min-w-0 flex-1">
                                  <div className="font-medium">{item.title}</div>
                                  <div className="mt-1 text-sm">{item.explanation}</div>
                                </div>
                                <Badge variant={item.priority === "Critical" || item.priority === "High" ? "warning" : "secondary"}>
                                  {item.priority} priority
                                </Badge>
                              </div>
                              <div className="mt-3 grid gap-2 text-xs sm:grid-cols-2">
                                <div><span className="text-muted-foreground">Evidence:</span> {item.evidence}</div>
                                <div><span className="text-muted-foreground">Suggested solution:</span> {item.solution}</div>
                                <div><span className="text-muted-foreground">Affected:</span> {item.table}{item.column && item.column !== "unknown" ? `.${item.column}` : ""}</div>
                                <div><span className="text-muted-foreground">Action:</span> {item.action}</div>
                              </div>
                              {decision ? (
                                <div className="mt-3 text-xs text-muted-foreground">Your decision: <b>{decision}</b></div>
                              ) : (
                                <div className="mt-3 flex flex-wrap gap-2">
                                  <Button size="sm" variant="outline" disabled={decideRecommendation.isPending}
                                    onClick={() => decideRecommendation.mutate({ index, decision: "accepted" })}>Accept</Button>
                                  <Button size="sm" variant="ghost" disabled={decideRecommendation.isPending}
                                    onClick={() => decideRecommendation.mutate({ index, decision: "rejected" })}>Reject</Button>
                                  <Button size="sm" variant="ghost" disabled={decideRecommendation.isPending}
                                    onClick={() => {
                                      const note = window.prompt("Describe how to modify this recommendation:");
                                      if (note?.trim()) decideRecommendation.mutate({ index, decision: "modified", note: note.trim() });
                                    }}>Modify</Button>
                                </div>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    ) : (
                      <Empty>No AI recommendations were returned. No findings should be inferred; review the deterministic assessment above.</Empty>
                    )}
                    {!migrationSession.approved && <Button variant="outline" onClick={() => approveAssessment.mutate()} disabled={approveAssessment.isPending || migrationSession.risks?.some((r: any) => r.severity === "Critical")}>
                      {approveAssessment.isPending ? <Spinner /> : <Check className="h-4 w-4" />}Approve migration plan
                    </Button>}
                    {migrationSession.risks?.some((r: any) => r.severity === "Critical") && <div className="text-xs text-destructive">Resolve all Critical risks before approval and execution.</div>}
                  </>)}
              </CardContent>
            </Card>)}
          {start.error && <Alert variant="error" title="Could not start transfer">{start.error.message}{(start.error as any).details?.problems?.map((x: string, i: number) => <div key={i}>• {x}</div>)}</Alert>}
        </div>)}

      <div className="mt-6 flex items-center justify-between">
        <Button variant="outline" onClick={() => setStep(step - 1)} disabled={step === 0}><ArrowLeft className="h-4 w-4" />Back</Button>
        {step < 4 ? <Button onClick={() => setStep(step + 1)} disabled={!canNext}>Next<ArrowRight className="h-4 w-4" /></Button>
          : <Button onClick={() => start.mutate()} disabled={!plan.data?.valid || start.isPending || !migrationSession?.approved}>{start.isPending ? <Spinner /> : <Play className="h-4 w-4" />}Approve and start transfer</Button>}
      </div>
    </>
  );
}
