import type { Connection, ConnectorsInfo, Dashboard, Job, LogEntry, MigrationSession, PlanTable, TableInfo, TableSchema, TestResult, TransferRequest } from "./types";

export class ApiError extends Error {
  constructor(message: string, public code = "error", public status = 0, public details: any = {}) { super(message); }
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch("/api" + path, { headers: { "Content-Type": "application/json" }, ...init });
  } catch {
    throw new ApiError("Cannot reach the backend API. Is it running on port 8000?", "network");
  }
  if (res.status === 204) return undefined as T;
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const e = body?.error;
    throw new ApiError(e?.message ?? `Request failed (${res.status})`, e?.code, res.status, e?.details);
  }
  return body as T;
}
const qs = (o: Record<string, string | number | undefined>) =>
  "?" + Object.entries(o).filter(([, v]) => v !== undefined && v !== "").map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`).join("&");
const post = (p: string, b: unknown) => req<any>(p, { method: "POST", body: JSON.stringify(b) });

export const api = {
  connectors: () => req<ConnectorsInfo>("/connectors"),
  dashboard: () => req<Dashboard>("/dashboard"),
  connections: (role?: string) => req<Connection[]>("/connections" + qs({ role })),
  deleteConnection: (id: string) => req<void>(`/connections/${id}`, { method: "DELETE" }),
  testSaved: (id: string) => post(`/connections/${id}/test`, {}) as Promise<TestResult>,
  testMysql: (b: any) => post("/connections/mysql/test", b) as Promise<TestResult>,
  createMysql: (b: any) => post("/connections/mysql", b) as Promise<Connection>,
  testDatabricks: (b: any) => post("/databricks/test", b) as Promise<TestResult>,
  createDatabricks: (b: any) => post("/connections/databricks", b) as Promise<Connection>,
  databases: (connection_id: string) => req<{ databases: string[] }>("/mysql/databases" + qs({ connection_id })),
  tables: (connection_id: string, database: string) => req<{ tables: TableInfo[] }>("/mysql/tables" + qs({ connection_id, database })),
  tableSchema: (connection_id: string, database: string, table: string) =>
    req<TableSchema>(`/mysql/tables/${encodeURIComponent(table)}/schema` + qs({ connection_id, database })),
  catalogs: (connection_id: string) => req<{ catalogs: string[] }>("/databricks/catalogs" + qs({ connection_id })),
  schemas: (connection_id: string, catalog: string) => req<{ schemas: string[] }>("/databricks/schemas" + qs({ connection_id, catalog })),
  destTables: (connection_id: string, catalog: string, schema: string) =>
    req<{ tables: string[] }>("/databricks/tables" + qs({ connection_id, catalog, schema })),
  validate: (b: TransferRequest) => post("/transfers/validate", b) as Promise<{ valid: boolean; tables: PlanTable[] }>,
  start: (b: TransferRequest) => post("/transfers", b) as Promise<Job>,
  jobs: (status?: string, limit = 100) => req<{ total: number; items: Job[] }>("/transfers" + qs({ status, limit })),
  job: (id: string) => req<Job>(`/transfers/${id}`),
  cancel: (id: string) => post(`/transfers/${id}/cancel`, {}) as Promise<Job>,
  logs: (id: string, after_id = 0) => req<{ items: LogEntry[] }>(`/transfers/${id}/logs` + qs({ after_id, limit: 1000 })),
  createMigrationSession: (b: TransferRequest) => post("/migration/sessions", { request: b }) as Promise<MigrationSession>,
  assessMigration: (id: string) => post(`/migration/sessions/${id}/assess`, {}) as Promise<MigrationSession>,
  approveMigration: (id: string) => post(`/migration/sessions/${id}/approve`, {}) as Promise<MigrationSession>,
  decideRecommendation: (id: string, item_index: number, decision: "accepted" | "rejected" | "modified", note?: string) =>
    post(`/migration/sessions/${id}/recommendations/decision`, { item_index, decision, note }) as Promise<MigrationSession>,
  migrationSession: (id: string) => req<MigrationSession>(`/migration/sessions/${id}`),
  migrationAssistant: (id: string, question: string) => post(`/migration/sessions/${id}/assistant`, { question }),
  migrationHistory: (id: string) => req<{ items: { id: number; role: string; content: string }[] }>(`/migration/sessions/${id}/assistant/history`),
  migrationReport: (id: string) => req<any>(`/migration/sessions/${id}/report`),
  aiStatus: () => req<{ provider: string; model: string; configured: boolean; message: string }>("/migration/ai/status"),
};
