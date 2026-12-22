// DingTalk media URLs support HTTPS. Reject non-image URL schemes and embedded credentials.
export function avatarUrl(value: unknown): string {
  if (typeof value !== 'string' || !value.trim()) return '';
  try {
    const input = value.trim();
    const url = new URL(input.startsWith('//') ? `https:${input}` : input);
    if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password) return '';
    url.protocol = 'https:';
    return url.href;
  } catch { return ''; }
}
