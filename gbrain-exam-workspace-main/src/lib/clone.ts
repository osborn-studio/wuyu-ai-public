// API papers and answers contain only JSON values. This creates an independent
// snapshot even when the browser or DingTalk WebView lacks structuredClone.
export function cloneJson<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}
