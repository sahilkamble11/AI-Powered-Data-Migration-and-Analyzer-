export type Role = "source" | "destination";
export interface Connection {
  id: string; role: Role; type: string; name: string; config: Record<string, any>;
  has_secret: boolean; created_at: string; last_test_ok: boolean | null;
  last_test_at: string | null; last_test_message: string | null;
}
export interface TestResult { ok: boolean; message: string; server_version?: string | null }
export interface TableInfo { name: string; approx_rows: number | null; size_bytes: number | null }
export interface ColumnInfo {
  name: string; source_type: string; nullable: boolean; is_primary_key: boolean; is_unique: boolean;
  databricks_type: string | null; note: string | null; warning: boolean; unsupported: boolean; can_be_watermark: boolean;
}
export interface TableSchema { table: string; approx_rows: number | null; primary_key: string[]; unique_keys: string[][]; columns: ColumnInfo[] }
export type Mode = "full_load" | "append" | "overwrite" | "incremental" | "merge";
export interface TableSpec {
  source_table: string; dest_table?: string; mode: Mode; columns?: string[] | null;
  merge_keys?: string[] | null; incremental_column?: string | null; incremental_write?: "append" | "merge";
}
export interface TransferRequest {
  name?: string; source_connection_id: string; destination_connection_id: string; source_database: string;
  destination: { catalog: string; schema: string }; tables: TableSpec[];
  options: { batch_size: number; on_conversion_error: "fail" | "skip"; continue_on_error: boolean };
  migration_session_id?: string;
}
export interface PlanTable {
  source_table: string; destination: string; mode: Mode; merge_keys: string[]; watermark_column: string | null;
  dest_exists: boolean; dest_rows: number | null; errors: string[]; warnings: string[]; valid: boolean;
  columns: { source: string; name: string; databricks_type: string; nullable: boolean }[];
}
export type JobStatus = "queued" | "running" | "succeeded" | "completed_with_warnings" | "partial_failure" | "failed" | "cancelled";
export interface TableRun {
  id: number; source_database: string; source_table: string; destination: string; mode: Mode; status: string;
  rows_read: number; rows_written: number; failed_rows: number; source_row_count: number | null;
  dest_row_count_before: number | null; dest_row_count_after: number | null; batches: number;
  verified: boolean | null; verification_note: string | null; warnings: string[]; error: string | null;
  watermark_column: string | null; watermark_before: string | null; watermark_after: string | null;
  started_at: string | null; finished_at: string | null; progress: number;
}
export interface Job {
  id: string; name: string; status: JobStatus; source_name: string; destination_name: string;
  total_tables: number; completed_tables: number; failed_tables: number; finished_tables: number;
  current_table: string | null; rows_read: number; rows_written: number; failed_rows: number; progress: number;
  error: string | null; created_at: string; started_at: string | null; finished_at: string | null;
  duration_seconds: number | null; tables?: TableRun[]; config?: any;
}
export interface LogEntry { id: number; ts: string; level: string; table: string | null; message: string }
export interface Dashboard {
  connections_total: number; source_connections: number; destination_connections: number;
  transfers_total: number; successful: number; failed: number; running: number; rows_written_total: number; recent: Job[];
}
export interface ConnectorsInfo { sources: { type: string; label: string; default_port: number | null }[] }

export interface MigrationRisk {
  id: string; category: string; severity: "Critical" | "High" | "Medium" | "Low";
  table: string; column: string | null; description: string; evidence: string;
  recommended_resolution: string;
}
export interface MigrationSession {
  id: string; name: string; status: string; analysis: any; profiling: any; risks: MigrationRisk[];
  recommendations: any; plan: any; approved: boolean; approved_at: string | null;
  transfer_job_id: string | null; report: any;
}

export interface AIRecommendationItem {
  title: string; explanation: string; evidence: string; solution: string;
  priority: "Critical" | "High" | "Medium" | "Low";
  table: string; column: string; action: string;
}
