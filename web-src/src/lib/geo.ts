export interface IpInfo {
  country_code?: string;
  country_name?: string;
  cloudflare?: boolean;
  bot?: string;
  private?: boolean;
}

/** Флаг страны из ISO-кода (региональные индикаторы). */
export function flagEmoji(code?: string): string {
  const cc = (code || '').toUpperCase();
  if (!/^[A-Z]{2}$/.test(cc)) return '';
  return String.fromCodePoint(
    ...[...cc].map((c) => 0x1F1E6 + c.charCodeAt(0) - 65));
}

export function ipInfoTitle(ip: string, info?: IpInfo | null): string {
  const parts = [ip];
  if (info) {
    if (info.cloudflare) parts.push('Cloudflare (edge-сервер, не посетитель)');
    else if (info.country_name)
      parts.push(info.country_name + (info.country_code ? ' (' + info.country_code + ')' : ''));
    if (info.bot) parts.push('поисковый робот: ' + info.bot);
    if (info.private) parts.push('локальный адрес');
  }
  return parts.join(' · ');
}

const BOT_UA: [RegExp, string][] = [
  [/googlebot/i, 'Googlebot'],
  [/bingbot/i, 'Bingbot'],
  [/yandexbot|yandeximages/i, 'YandexBot'],
  [/duckduckbot/i, 'DuckDuckBot'],
  [/baiduspider/i, 'Baiduspider'],
  [/applebot/i, 'Applebot'],
  [/petalbot/i, 'PetalBot'],
  [/gptbot/i, 'GPTBot'],
  [/claudebot|claude-web/i, 'ClaudeBot'],
  [/perplexitybot/i, 'PerplexityBot'],
  [/ccbot/i, 'CCBot'],
  [/bytespider/i, 'Bytespider'],
  [/amazonbot/i, 'Amazonbot'],
  [/seznambot/i, 'SeznamBot'],
  [/qwantify/i, 'Qwantify'],
  [/facebookexternalhit/i, 'Facebook'],
  [/twitterbot/i, 'Twitterbot'],
];

/** Имя поискового робота из строки UA (для журналов). */
export function botNameFromUa(ua: string): string {
  const text = String(ua || '');
  for (const [rx, name] of BOT_UA) {
    if (rx.test(text)) return name;
  }
  return '';
}
