export function fileName(path) {
  if (typeof path !== 'string') return '';
  return path.replace(/[\\/]+$/, '').split(/[\\/]/).at(-1) || path;
}

export function isAbsoluteFilePath(value) {
  return typeof value === 'string' && /^(?:\/|~\/|[A-Za-z]:[\\/]|\\\\)/.test(value);
}
