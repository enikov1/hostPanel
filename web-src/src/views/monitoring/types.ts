/* ============ Типы данных API для страниц Обзор / Живучесть / Службы ============ */

export interface SvcInfo {
  name: string;
  state: string;
  exists: boolean;
  uptime_sec?: number;
  uptime_h?: string;
  since?: string;
}

export interface Metrics {
  cpu: number;
  cores: number;
  hist: number[];
  ram: { used: number; total: number; percent: number };
  disk: { used: number; total: number; percent: number };
  net: { in_mbit: number; out_mbit: number; available?: boolean };
  uptime_sec: number;
  load: number[];
  cpu_model?: string;
  cpu_mhz?: number;
  swap?: { total: number; used: number; free: number; percent: number };
  processes?: number;
  os?: { name: string; kernel: string; arch: string; hostname: string };
  disks?: DiskInfo[];
}

export interface DiskInfo {
  mount: string;
  device: string;
  fs: string;
  total: number;
  used: number;
  free: number;
  percent: number;
}

export interface ProcInfo {
  pid: number;
  name: string;
  cpu: number;
  mem: number;
  rss: number;
  args: string;
}

export interface SystemInfo {
  os: {
    name: string; kernel: string; arch: string; hostname: string;
    virt: string; timezone: string;
  };
  cpu: {
    model: string; mhz: number; cores: number; threads: number;
    physical: number; mhz_all: number[];
  };
  ram: {
    total: number; used: number; free: number; available: number;
    cached: number; buffers: number; percent: number;
  };
  swap: { total: number; used: number; free: number; percent: number };
  disks: DiskInfo[];
  disk_total: number;
  disk_used: number;
  disk_percent: number;
  load: number[];
  uptime_sec: number;
  processes: number;
  top: ProcInfo[];
  interfaces: { ip: string; iface: string; prefix: number }[];
  server_time: string;
}

export interface NotificationItem {
  ts: string;
  text: string;
  level?: string;
}

export interface OverviewData {
  metrics: Metrics;
  services: SvcInfo[];
  sites_count: number;
  sites_enabled: number;
  sites_maintenance: number;
  dbs_count: number;
  backups_count: number;
  sites_load?: { cpu: number; mem_mb: number; php_workers: number };
  notifications?: NotificationItem[];
}

export interface SiteRow {
  id: number;
  domain: string;
  enabled: boolean;
  maintenance: boolean;
  [k: string]: any;
}

export interface HealthLast {
  ok: boolean;
  ms: number;
  code?: number;
  ext?: { ok: boolean };
  error?: string;
  via?: string;
}

export interface HealthReport {
  uptime_24h?: number | null;
  uptime_7d?: number | null;
  last?: HealthLast;
  incidents?: { start: string }[];
  series?: { ok: boolean; ms: number }[];
}
