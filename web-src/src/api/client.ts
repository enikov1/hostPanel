/* ============ API-клиент: fetch + JSON + обработка ошибок ============ */
import { beginBusy, endBusy, busyLabel } from '../lib/busy';
import { reportNetworkError, waitForNetwork } from '../lib/network';

/** Хук «сессия истекла» — регистрируется в App.vue (переход на экран входа). */
let onUnauthorized: (() => void) | null = null;
export function setUnauthorizedHook(fn: (() => void) | null): void {
  onUnauthorized = fn;
}

export class ApiError extends Error {
  constructor(message: string) { super(message); }
}

/** Сетевая ошибка: показывается общим окном «Нет связи», а не тостом. */
export class NetworkError extends ApiError {
  network = true;
  constructor(message = 'Нет связи с сервером') { super(message); }
}

interface ApiOptions {
  method?: string;
  body?: unknown;
}

function isGateway(status: number): boolean {
  return status === 502 || status === 503 || status === 504;
}

/** fetch с обработкой сети: GET после восстановления повторяется сам. */
async function fetchWithNetwork(path: string, init: RequestInit): Promise<Response> {
  const method = String(init.method || 'GET').toUpperCase();
  const maxAttempts = method === 'GET' ? 5 : 1;
  let lastStatus = 0;
  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    let r: Response;
    try {
      r = await fetch(path, init);
    } catch (e) {
      reportNetworkError(e);
      if (method !== 'GET' || attempt >= maxAttempts) throw new NetworkError();
      await waitForNetwork();
      await new Promise((r2) => setTimeout(r2, 500));
      continue;
    }
    if (isGateway(r.status)) {
      lastStatus = r.status;
      reportNetworkError(new Error('HTTP ' + r.status));
      if (method !== 'GET' || attempt >= maxAttempts) {
        throw new NetworkError('Сервер временно недоступен');
      }
      await waitForNetwork();
      await new Promise((r2) => setTimeout(r2, 500));
      continue;
    }
    return r;
  }
  throw new NetworkError(lastStatus
    ? 'Сервер не отвечает (HTTP ' + lastStatus + ')'
    : 'Нет связи с сервером');
}

/** Разбор ответа как JSON с понятной ошибкой вместо SyntaxError. */
async function parseJson(r: Response): Promise<any> {
  const text = await r.text();
  try {
    return JSON.parse(text);
  } catch {
    const ct = (r.headers.get('Content-Type') || '').toLowerCase();
    if (r.status >= 500 && !ct.includes('json')) {
      // HTML-страница 502/500 от nginx/прокси — это сетевой сбой
      reportNetworkError(new Error('HTTP ' + r.status));
      throw new NetworkError('Сервер вернул ошибку ' + r.status);
    }
    throw new ApiError('Сервер вернул ошибку (код ' + r.status + ')');
  }
}

/** Общая обработка ответа: 401 → хук выхода, ошибка сервера → ApiError. */
async function handleResponse(r: Response): Promise<any> {
  if (r.status === 401) {
    if (onUnauthorized) onUnauthorized();
    throw new ApiError('требуется вход');
  }
  if (isGateway(r.status)) {
    reportNetworkError(new Error('HTTP ' + r.status));
    throw new NetworkError();
  }
  const j = await parseJson(r);
  if (j && j.ok === false) throw new ApiError(j.error || 'ошибка запроса');
  return j;
}

/** Аутентификация — HttpOnly-cookie (SameSite=Strict); CSRF на сервере
 *  проверяется по Origin, токен в localStorage не хранится. */
export async function api(path: string, opts: ApiOptions = {}): Promise<any> {
  const init: RequestInit = {
    method: opts.method || 'GET',
    headers: {} as Record<string, string>,
  };
  if (opts.body !== undefined) {
    init.method = opts.method || 'POST';
    (init.headers as Record<string, string>)['Content-Type'] = 'application/json';
    init.body = JSON.stringify(opts.body);
  }
  beginBusy(busyLabel(path));
  try {
    const r = await fetchWithNetwork(path, init);
    return await handleResponse(r);
  } finally {
    endBusy();
  }
}

/** POST multipart/form-data (загрузка файлов, импорт). */
export async function apiForm(path: string, fd: FormData): Promise<any> {
  beginBusy(busyLabel(path));
  try {
    const r = await fetchWithNetwork(path, { method: 'POST', body: fd });
    const j = await handleResponse(r);
    if (!j.ok) throw new ApiError(j.error || 'ошибка запроса');
    return j;
  } finally {
    endBusy();
  }
}

/** Скачивание файла через API с проверкой ошибок. */
export async function downloadFile(url: string, fallbackName: string): Promise<void> {
  let r: Response;
  try {
    r = await fetch(url);
  } catch (e) {
    reportNetworkError(e);
    throw new NetworkError();
  }
  if (r.status === 401) {
    if (onUnauthorized) onUnauthorized();
    throw new ApiError('требуется вход');
  }
  const ct = r.headers.get('Content-Type') || '';
  if (ct.includes('application/json')) {
    const j = await parseJson(r);
    throw new ApiError(j.error || 'ошибка скачивания');
  }
  if (!r.ok) {
    if (r.status >= 500) {
      reportNetworkError(new Error('HTTP ' + r.status));
      throw new NetworkError();
    }
    throw new ApiError('Сервер вернул ошибку (код ' + r.status + ')');
  }
  const blob = await r.blob();
  const cd = r.headers.get('Content-Disposition') || '';
  const m = cd.match(/filename="([^"]+)"/);
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = m ? m[1] : fallbackName;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 10000);
}
