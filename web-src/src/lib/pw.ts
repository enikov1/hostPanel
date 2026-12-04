/* ============ Пароли: генерация и оценка силы (UI — в PwField.vue) ============ */

/** Криптостойкое случайное целое [0, n) без смещения. */
function randInt(n: number): number {
  const c = globalThis.crypto;
  if (!c || !c.getRandomValues) {
    return Math.floor(Math.random() * n); // очень старый браузер
  }
  const lim = Math.floor(0x100000000 / n) * n;
  const buf = new Uint32Array(1);
  for (;;) {
    c.getRandomValues(buf);
    if (buf[0] < lim) return buf[0] % n;
  }
}

export function genPassword(len = 16): string {
  const a = 'abcdefghjkmnpqrstuvwxyz', A = 'ABCDEFGHJKMNPQRSTUVWXYZ',
        d = '23456789', s = '!@#$%&*_-+=';
  const all = a + A + d + s;
  const pick = (set: string) => set[randInt(set.length)];
  const chars = (pick(a) + pick(A) + pick(d) + pick(s)).split('');
  while (chars.length < len) chars.push(pick(all));
  // Фишер–Йетс: sort(() => Math.random()-0.5) не даёт равномерной перестановки
  for (let i = chars.length - 1; i > 0; i--) {
    const j = randInt(i + 1);
    [chars[i], chars[j]] = [chars[j], chars[i]];
  }
  return chars.join('');
}

export function pwStrength(pw: string): number {
  if (!pw) return 0;
  let score = 0;
  if (pw.length >= 8) score++;
  if (pw.length >= 12) score++;
  if (/[a-z]/.test(pw) && /[A-Z]/.test(pw)) score++;
  if (/\d/.test(pw)) score++;
  if (/[^a-zA-Z0-9]/.test(pw)) score++;
  return Math.min(3, Math.floor(score / 2) + (score >= 4 ? 1 : 0));
}
