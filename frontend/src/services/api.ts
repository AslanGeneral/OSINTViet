import {
  Article,
  MacroBreakdownResponse,
  ParametersData,
  PipelineRunRequest,
  PipelineOutput,
  SiteConfig,
  SystemStats,
} from '../types';

const API_BASE = '/api/v1';
const ADMIN_PASSCODE_KEY = 'admin_passcode';

export function storeAdminPasscode(passcode: string): void {
  sessionStorage.setItem(ADMIN_PASSCODE_KEY, passcode);
}

export function clearAdminPasscode(): void {
  sessionStorage.removeItem(ADMIN_PASSCODE_KEY);
}

export function hasAdminPasscode(): boolean {
  return Boolean(sessionStorage.getItem(ADMIN_PASSCODE_KEY));
}

function adminHeaders(
  extra: Record<string, string> = {}
): Record<string, string> {
  const headers: Record<string, string> = { ...extra };
  const passcode = sessionStorage.getItem(ADMIN_PASSCODE_KEY) || '';
  if (passcode) {
    headers['X-Admin-Passcode'] = passcode;
  }
  return headers;
}

async function adminFetch(
  input: string,
  init: RequestInit = {}
): Promise<Response> {
  const headers = adminHeaders(
    (init.headers as Record<string, string> | undefined) || {}
  );
  const res = await fetch(input, { ...init, headers });
  if (res.status === 401) {
    clearAdminPasscode();
    throw new Error(
      'Phiên quản trị không hợp lệ hoặc đã hết hạn. Vui lòng đăng nhập lại.'
    );
  }
  return res;
}

export async function verifyAdminPasscode(passcode: string): Promise<void> {
  const res = await fetch(`${API_BASE}/admin/verify`, {
    method: 'POST',
    headers: { 'X-Admin-Passcode': passcode },
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `HTTP ${res.status}`);
  }
}

async function errorFromResponse(res: Response, fallback: string): Promise<Error> {
  let detail: unknown = null;
  try {
    const body = await res.json();
    detail = (body as { detail?: unknown })?.detail ?? body;
  } catch {
    detail = null;
  }
  if (typeof detail === 'string' && detail.trim()) {
    return new Error(detail);
  }
  if (detail && typeof detail === 'object') {
    const record = detail as Record<string, unknown>;
    if (typeof record.message === 'string' && record.message.trim()) {
      return new Error(record.message);
    }
  }
  return new Error(`${fallback} (HTTP ${res.status})`);
}

export async function fetchArticles(limit = 10, offset = 0): Promise<Article[]> {
  const res = await fetch(`${API_BASE}/reading-room/articles?limit=${limit}&offset=${offset}`);
  if (!res.ok) {
    throw await errorFromResponse(res, 'Không tải được danh sách bài viết');
  }
  return await res.json();
}

export interface UnifiedApiConfigData {
  enabled: boolean;
  provider_name: string;
  api_key?: string;
  base_url: string;
  model_name: string;
  is_configured?: boolean;
  masked_key?: string;
  current_llm_provider?: string;
}

export async function fetchUnifiedApiConfig(): Promise<UnifiedApiConfigData> {
  const res = await adminFetch(`${API_BASE}/admin/unified-api`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return await res.json();
}

export async function saveUnifiedApiConfig(payload: {
  enabled: boolean;
  provider_name: string;
  api_key: string;
  base_url: string;
  model_name: string;
}): Promise<any> {
  const res = await adminFetch(`${API_BASE}/admin/unified-api`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `HTTP ${res.status}`);
  }
  return await res.json();
}

export async function testUnifiedApi(payload?: {
  api_key?: string;
  base_url?: string;
  model_name?: string;
}): Promise<any> {
  const res = await adminFetch(`${API_BASE}/admin/unified-api/test`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload || {}),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `HTTP ${res.status}`);
  }
  return await res.json();
}

export async function purgeAllArticles(): Promise<any> {
  const res = await adminFetch(`${API_BASE}/admin/articles`, {
    method: 'DELETE',
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return await res.json();
}

export async function fetchArticleDetail(id: string): Promise<Article> {
  const res = await fetch(`${API_BASE}/reading-room/articles/${id}`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return await res.json();
}

export async function analyzeArticleBreakdown(
  raw_article_text: string,
  source_url = ''
): Promise<MacroBreakdownResponse> {
  const res = await fetch(`${API_BASE}/reading-room/breakdown`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ raw_article_text, source_url }),
  });
  if (!res.ok) {
    throw await errorFromResponse(res, 'Không phân tích được bài viết');
  }
  return await res.json();
}

export async function fetchParameters(country = 'vietnam'): Promise<ParametersData> {
  const res = await fetch(`${API_BASE}/indicating-room/parameters?country=${encodeURIComponent(country)}`);
  if (!res.ok) {
    throw await errorFromResponse(res, 'Không tải được dữ liệu chỉ số');
  }
  return await res.json();
}

export async function triggerLiveScrape(country = 'vietnam'): Promise<{ status: string; message: string }> {
  const res = await fetch(`${API_BASE}/indicating-room/live-fetch`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ country }),
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return await res.json();
}

export async function runPipelineV2(request: PipelineRunRequest): Promise<PipelineOutput> {
  const res = await fetch(`${API_BASE}/pipeline-v2/run`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(request),
  });
  if (!res.ok) {
    throw await errorFromResponse(res, 'Pipeline execution failed');
  }
  return await res.json();
}

export async function fetchSiteConfig(): Promise<SiteConfig> {
  const res = await fetch(`${API_BASE}/admin/site-config`);
  if (!res.ok) {
    throw await errorFromResponse(res, 'Không tải được cấu hình hiển thị');
  }
  return await res.json();
}

export async function updateSiteConfig(config: Partial<SiteConfig>): Promise<{ message: string; config: SiteConfig }> {
  const res = await adminFetch(`${API_BASE}/admin/site-config`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(config),
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return await res.json();
}

export async function fetchSystemStats(): Promise<SystemStats> {
  const res = await adminFetch(`${API_BASE}/admin/system-stats`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return await res.json();
}

export async function testApi(target: string): Promise<any> {
  const res = await adminFetch(`${API_BASE}/admin/test-api`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ target }),
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return await res.json();
}

export async function publishArticle(data: {
  title: string;
  chapeau: string;
  content: string;
  thumbnail?: string;
  source?: string;
  url?: string;
  domain_tag?: string;
}): Promise<any> {
  const res = await adminFetch(`${API_BASE}/admin/articles`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return await res.json();
}

export async function fetchErrorLogs(): Promise<any> {
  const res = await adminFetch(`${API_BASE}/admin/error-logs`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return await res.json();
}
