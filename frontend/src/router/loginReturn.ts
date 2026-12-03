export function loginReturn(next: unknown, fallback = '/problems') {
  return typeof next === 'string' &&
    next.startsWith('/') &&
    !next.startsWith('//') &&
    !next.includes('\\')
    ? next
    : fallback
}
