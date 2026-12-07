/**
 * 實驗量測的紀錄與匯出。一次掃描存一列，之後整批匯出做統計。
 *
 * 為什麼存在 App 而不是伺服器
 * ------------------------
 * 要量的其中一段就是「手機到 Fog」，那一段**只有手機量得到**。而個人化資料
 * 不上雲是本專案明文的界線（CLAUDE.md「慣例」），所以紀錄也留在裝置上，
 * 由使用者自己匯出——不自動回傳。
 *
 * 時鐘的處理
 * --------
 * 決策單 #15「五段延遲的時鐘校正方式」至今未定，理由是**跨機器相減會被時鐘
 * 偏移汙染**。所以這裡也不比對不同機器的時刻：
 *   - `total_ms` 是手機自己量的（`Date.now()` 兩次相減，同一個時鐘）
 *   - 其餘每一段都是那一層自己量的時距，經 HTTP 標頭帶回來
 *   - 「網路時間」不直接量，用相鄰兩層的差推估——那個推估仍無需校正
 *
 * ⚠ `Date.now()` 會被系統校時影響。RN 沒有穩定可用的單調時鐘，
 *   所以極少數紀錄可能出現負值或暴增；統計時用中位數而不是平均，
 *   並保留原始列以便剔除。
 */
import AsyncStorage from '@react-native-async-storage/async-storage';

const KEY = 'foodscan.telemetry.v1';
/**
 * 上限。超過就丟最舊的——實驗跑久了不該把裝置存滿。
 * 原本是 500；自動量測一批就可能上百筆，500 會在匯出前把前一批靜默丟掉。
 * 一筆約 0.5 KB，2000 筆約 1 MB，仍遠低於 AsyncStorage 的容量限制。
 */
export const MAX_RECORDS = 2000;

export type TimingSegments = Record<string, number>;

const DEMO_TRACE_URL = process.env.EXPO_PUBLIC_DEMO_TRACE_URL;

type DemoTrace = Pick<ScanRecord, 'request_id' | 'endpoint'> & (
  { phase: 'started' } |
  Pick<ScanRecord, 'total_ms' | 'fog_node' | 'fog_py' | 'cloud' | 'cache' | 'http_status'> &
  { phase: 'success' | 'degraded' | 'failed' }
);

/** Optional live demo feed. Only status and timings leave the phone. */
export async function publishDemoTrace(event: DemoTrace): Promise<void> {
  if (!DEMO_TRACE_URL) return;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 4000);
  try {
    await fetch(DEMO_TRACE_URL, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(event),
      signal: controller.signal,
    });
  } catch {
    // The demo feed is independent of scanning.
  } finally {
    clearTimeout(timer);
  }
}

export interface ScanRecord {
  /** 與三層的紀錄對得起來的關聯鍵，由 App 產生並逐層轉發。 */
  request_id: string;
  /** ISO 時刻。**只用於排序與人工對照，不參與任何相減。** */
  at: string;
  endpoint: 'fog' | 'cloud';
  barcode: string;
  n_images: number;
  /** 送出去的 base64 總長度，用來看「圖片大小 vs 延遲」有沒有關係。 */
  payload_chars: number;
  upload_mode?: 'json' | 'multipart';

  http_status: number | null;
  /** 手機自己量的往返時間（同一個時鐘，可信）。 */
  total_ms: number;
  /** 各層自己量的時距，key 見 server/telemetry.py 的說明。 */
  fog_node: TimingSegments | null;
  fog_py: TimingSegments | null;
  cloud: TimingSegments | null;
  /** Client fetch may include response-body receipt on React Native; not pure upload time. */
  client?: TimingSegments;
  /** `X-Cache`：HIT／HIT-RAW／MISS／BYPASS／DEGRADED。 */
  cache: string | null;
  /**
   * 這一次有沒有開測試模式（X-Bypass-Cache）。
   * **必須記**：不記的話資料會混著命中快取與完整路徑兩種，
   * 算出來的延遲中位數不代表任何一種。
   */
  bypass_cache: boolean;
  /** 這一次有沒有開「只用本機辨識」（X-Local-Only）。舊紀錄沒有這欄。 */
  local_only?: boolean;

  // ── 結果面。**刻意記「有幾項」而不是記內容** ────────────────────────────
  // 一是隱私（照片與成分原文不留在紀錄裡），二是這些才是能拿來算指標的欄位。
  status: string | null;
  health_score: number | null;
  risk_level: string | null;
  n_additives: number | null;
  /** 降階與失敗要能分開統計——那是最需要量的兩類。 */
  degraded: boolean;
  /**
   * Cloud 連不上時 Fog 回的過期快取（回應本文的 `_offline_mode`）。
   * **不能從 `cache` 欄判斷**：Python 層標的 STALE 不會經過 Node 層傳回來。
   */
  offline_mode?: boolean;
  error: string | null;

  // ── 自動量測（batchRunner）才有 ────────────────────────────────────────
  // 一般掃描這三欄是 null。舊紀錄沒有這三欄。
  /** 同一批自動量測共用一個 id，匯出後用它分組。 */
  run_id?: string | null;
  /**
   * 使用者自己填的條件標籤（例如 wifi、4g、cloud_down）。
   * 系統量不到「現在是什麼網路、Cloud 有沒有關」，**只能由操作的人標記**，
   * 不標的話幾種條件的資料匯出後會混在一起分不開。
   */
  /** 實際送往的 Fog 位址（例如 http://192.168.30.169:3001）；直連 Cloud 時為 null。
   *  條件標籤是人填的，這欄是程式記的——兩者對不上時以這欄為準。 */
  fog_base?: string | null;
  run_label?: string | null;
  /** 這一批裡的第幾次（從 1 起算）。 */
  seq?: number | null;

  // ── 逐案跑測試集才有 ─────────────────────────────────────────────────
  /** 測試集的案例編號，用來對正解，也能與 Cloud 的 scan_uploads 對起來。 */
  case_id?: string | null;
  /** 測試包的凍結版本 tag。 */
  pack_version?: string | null;
  /** 這一次所有照片的壓縮耗時合計（毫秒）——五段延遲的第一段。 */
  compress_ms?: number | null;
}

export function newRequestId(): string {
  // 只用標頭安全的字元（server/telemetry.py 的 _SAFE_ID 會擋掉其餘的）。
  const r = Math.random().toString(36).slice(2, 10);
  return `app-${Date.now().toString(36)}-${r}`;
}

/** `vision=10412;total=13150` → `{vision:10412,total:13150}`。壞的段落丟掉。 */
export function parseTiming(value: string | null): TimingSegments | null {
  if (!value) return null;
  const out: TimingSegments = {};
  for (const part of value.split(';')) {
    const i = part.indexOf('=');
    if (i < 0) continue;
    const n = Number(part.slice(i + 1).trim());
    if (Number.isFinite(n)) out[part.slice(0, i).trim()] = n;
  }
  return Object.keys(out).length ? out : null;
}

export async function load(): Promise<ScanRecord[]> {
  try {
    const raw = await AsyncStorage.getItem(KEY);
    return raw ? (JSON.parse(raw) as ScanRecord[]) : [];
  } catch {
    // 讀不到就當成空的。埋點壞掉不該讓 App 起不來。
    return [];
  }
}

export async function append(rec: ScanRecord): Promise<void> {
  try {
    const all = await load();
    all.push(rec);
    await AsyncStorage.setItem(
      KEY, JSON.stringify(all.slice(-MAX_RECORDS)));
  } catch {
    // 寫不進去就算了——量測不該影響使用者實際在做的事。
  }
}

export async function clear(): Promise<void> {
  try {
    await AsyncStorage.removeItem(KEY);
  } catch { /* 同上 */ }
}

/**
 * 匯出成 CSV。欄位是攤平的，可直接丟進 pandas／Excel。
 *
 * 各層的段落名稱是動態的（reader 的段落會隨管線增減），所以先掃過全部紀錄
 * 收集欄位，缺的填空字串——**不填 0**，「沒量到」與「0 毫秒」是兩件事。
 */
export function toCSV(records: ScanRecord[]): string {
  const segCols = new Set<string>();
  for (const r of records) {
    for (const [layer, seg] of [['node', r.fog_node], ['py', r.fog_py], ['cloud', r.cloud], ['client', r.client]] as const) {
      if (seg) for (const k of Object.keys(seg)) segCols.add(`${layer}_${k}`);
    }
  }
  const base = ['request_id', 'at', 'run_id', 'run_label', 'fog_base', 'seq', 'case_id', 'pack_version',
                'compress_ms', 'endpoint', 'barcode',
                'n_images', 'payload_chars', 'upload_mode', 'http_status', 'total_ms', 'cache', 'bypass_cache',
                'local_only', 'offline_mode', 'status', 'health_score', 'risk_level',
                'n_additives', 'degraded', 'error'];
  const cols = [...base, ...[...segCols].sort()];

  const cell = (v: unknown) => {
    if (v === null || v === undefined) return '';
    const s = String(v);
    return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const lines = [cols.join(',')];
  for (const r of records) {
    const flat: Record<string, unknown> = { ...r };
    for (const [layer, seg] of [['node', r.fog_node], ['py', r.fog_py], ['cloud', r.cloud], ['client', r.client]] as const) {
      if (seg) for (const [k, v] of Object.entries(seg)) flat[`${layer}_${k}`] = v;
    }
    lines.push(cols.map(c => cell(flat[c])).join(','));
  }
  return lines.join('\n');
}

/** 現場快速看一眼用的摘要。中位數而不是平均——見檔頭關於時鐘的但書。 */
export function summarize(records: ScanRecord[]) {
  const ok = records.filter(r => r.http_status === 200 && !r.degraded && !r.error);
  const med = (xs: number[]) => {
    if (!xs.length) return null;
    const s = [...xs].sort((a, b) => a - b);
    return s[Math.floor(s.length / 2)];
  };
  return {
    n: records.length,
    n_ok: ok.length,
    n_degraded: records.filter(r => r.degraded).length,
    n_error: records.filter(r => r.error).length,
    median_total_ms: med(ok.map(r => r.total_ms)),
    median_cloud_vision_ms: med(ok.map(r => r.cloud?.vision).filter((v): v is number => v != null)),
    median_additives: med(ok.map(r => r.n_additives).filter((v): v is number => v != null)),
  };
}
