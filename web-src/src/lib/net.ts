/* Проверка IP/подсетей на клиенте (IPv4/IPv6, CIDR). */
const IPV4 = /^(\d{1,3}\.){3}\d{1,3}$/;

function ipv4ok(v: string): boolean {
  if (!IPV4.test(v)) return false;
  return v.split('.').every((p) => Number(p) <= 255);
}

function ipv6ok(v: string): boolean {
  try {
    new URL('http://[' + v + ']');
    return v.includes(':');
  } catch {
    return false;
  }
}

export function isValidIp(value: string): boolean {
  const v = (value || '').trim();
  if (!v) return false;
  return v.includes(':') ? ipv6ok(v) : ipv4ok(v);
}

export function isValidNet(value: string): boolean {
  const v = (value || '').trim();
  if (!v) return false;
  if (!v.includes('/')) return isValidIp(v);
  const [ip, mask] = v.split('/');
  const num = Number(mask);
  if (!ip || !Number.isInteger(num)) return false;
  if (ip.includes(':')) return ipv6ok(ip) && num >= 0 && num <= 128;
  return ipv4ok(ip) && num >= 0 && num <= 32;
}
