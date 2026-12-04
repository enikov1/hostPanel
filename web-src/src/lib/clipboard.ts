/* ============ Копирование в буфер ============ */

function markCopied(btn?: HTMLElement): void {
  if (!btn) return;
  btn.classList.add('copied');
  setTimeout(() => btn.classList.remove('copied'), 900);
}

function legacyCopy(text: string): boolean {
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.style.position = 'fixed';
  ta.style.left = '-9999px';
  ta.setAttribute('readonly', '');
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
  ta.remove();
  return ok;
}

/** Копирует текст. На HTTP (без TLS) navigator.clipboard отсутствует —
 *  раньше обращение к нему падало синхронно и запасной путь не работал. */
export function copyText(text: string, btn?: HTMLElement): void {
  const done = (): void => markCopied(btn);
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done).catch(() => {
        if (legacyCopy(text)) done();
      });
      return;
    }
  } catch (e) { /* insecure context — идём в fallback */ }
  if (legacyCopy(text)) done();
}
