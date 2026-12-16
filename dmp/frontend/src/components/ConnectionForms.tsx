import { useMutation } from "@tanstack/react-query";
import { CheckCircle2, PlugZap, Save, XCircle } from "lucide-react";
import { useState } from "react";
import { api } from "@/lib/api";
import type { Connection, TestResult } from "@/lib/types";
import { Alert, Button, Field, Input, Select, Spinner, Textarea } from "./ui";

function useForm<T extends Record<string, any>>(initial: T) {
  const [v, setV] = useState<T>(initial);
  const [tested, setTested] = useState<TestResult | null>(null);
  const set = (k: keyof T, val: any) => { setV((p) => ({ ...p, [k]: val })); setTested(null); };
  return { v, set, tested, setTested };
}

function Actions({ onTest, onSave, testing, saving, tested, error }: any) {
  return (
    <div className="space-y-3">
      {tested && (tested.ok
        ? <Alert variant="success"><span className="inline-flex items-center gap-1.5"><CheckCircle2 className="h-4 w-4" />{tested.message}</span></Alert>
        : <Alert variant="error"><span className="inline-flex items-start gap-1.5"><XCircle className="mt-0.5 h-4 w-4 shrink-0" />{tested.message}</span></Alert>)}
      {error && <Alert variant="error">{error}</Alert>}
      <div className="flex justify-end gap-2">
        <Button variant="outline" onClick={onTest} disabled={testing}>{testing ? <Spinner /> : <PlugZap className="h-4 w-4" />}Test connection</Button>
        <Button onClick={onSave} disabled={!tested?.ok || saving} title={tested?.ok ? "" : "Test the connection successfully before saving"}>
          {saving ? <Spinner /> : <Save className="h-4 w-4" />}Save connection</Button>
      </div>
    </div>
  );
}

export function MySQLForm({ onSaved }: { onSaved: (c: Connection) => void }) {
  const { v, set, tested, setTested } = useForm({ name: "", host: "", port: 3306, username: "", password: "", database: "", ssl_mode: "disabled", ssl_ca_pem: "" });
  const payload = () => ({ ...v, port: Number(v.port) || 3306, database: v.database || null, ssl_ca_pem: v.ssl_ca_pem || null });
  const test = useMutation({ mutationFn: () => api.testMysql(payload()), onSuccess: setTested, onError: (e: Error) => setTested({ ok: false, message: e.message }) });
  const save = useMutation({ mutationFn: () => api.createMysql(payload()), onSuccess: onSaved });
  return (
    <div className="space-y-4">
      <Field label="Connection name"><Input value={v.name} onChange={(e) => set("name", e.target.value)} placeholder="Production MySQL" /></Field>
      <div className="grid grid-cols-3 gap-3">
        <div className="col-span-2"><Field label="Host"><Input value={v.host} onChange={(e) => set("host", e.target.value)} placeholder="db.example.com" /></Field></div>
        <Field label="Port"><Input type="number" value={v.port} onChange={(e) => set("port", e.target.value)} /></Field>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Username"><Input value={v.username} onChange={(e) => set("username", e.target.value)} autoComplete="off" /></Field>
        <Field label="Password"><Input type="password" value={v.password} onChange={(e) => set("password", e.target.value)} autoComplete="new-password" /></Field>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Default database (optional)"><Input value={v.database} onChange={(e) => set("database", e.target.value)} /></Field>
        <Field label="SSL mode"><Select value={v.ssl_mode} onChange={(e) => set("ssl_mode", e.target.value)}>
          <option value="disabled">Disabled</option><option value="required">Required (no verification)</option>
          <option value="verify_ca">Verify CA</option><option value="verify_identity">Verify CA + hostname</option></Select></Field>
      </div>
      {(v.ssl_mode === "verify_ca" || v.ssl_mode === "verify_identity") && (
        <Field label="CA certificate (PEM)"><Textarea value={v.ssl_ca_pem} onChange={(e) => set("ssl_ca_pem", e.target.value)} placeholder="-----BEGIN CERTIFICATE-----" /></Field>)}
      <Actions onTest={() => test.mutate()} onSave={() => save.mutate()} testing={test.isPending} saving={save.isPending}
        tested={tested} error={save.error?.message} />
    </div>
  );
}

export function DatabricksForm({ onSaved }: { onSaved: (c: Connection) => void }) {
  const { v, set, tested, setTested } = useForm({ name: "", workspace_url: "", http_path: "", access_token: "", staging_volume: "" });
  const payload = () => ({ ...v, staging_volume: v.staging_volume || null });
  const test = useMutation({ mutationFn: () => api.testDatabricks(payload()), onSuccess: setTested, onError: (e: Error) => setTested({ ok: false, message: e.message }) });
  const save = useMutation({ mutationFn: () => api.createDatabricks(payload()), onSuccess: onSaved });
  return (
    <div className="space-y-4">
      <Field label="Connection name"><Input value={v.name} onChange={(e) => set("name", e.target.value)} placeholder="Analytics workspace" /></Field>
      <Field label="Workspace URL"><Input value={v.workspace_url} onChange={(e) => set("workspace_url", e.target.value)} placeholder="https://adb-1234567890123456.7.azuredatabricks.net" /></Field>
      <Field label="SQL warehouse HTTP path" hint="SQL Warehouses → your warehouse → Connection details"><Input value={v.http_path} onChange={(e) => set("http_path", e.target.value)} placeholder="/sql/1.0/warehouses/abcdef1234567890" /></Field>
      <Field label="Personal access token" hint="Stored encrypted; never shown again."><Input type="password" value={v.access_token} onChange={(e) => set("access_token", e.target.value)} autoComplete="new-password" placeholder="dapi…" /></Field>
      <Field label="Staging volume (recommended)" hint="catalog.schema.volume — enables fast Parquet loading via a Unity Catalog Volume. Leave empty to use slower INSERT loading.">
        <Input value={v.staging_volume} onChange={(e) => set("staging_volume", e.target.value)} placeholder="main.default.migration_staging" /></Field>
      <Actions onTest={() => test.mutate()} onSave={() => save.mutate()} testing={test.isPending} saving={save.isPending}
        tested={tested} error={save.error?.message} />
    </div>
  );
}
