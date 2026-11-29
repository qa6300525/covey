// 请求出错了值不值得再试（T86 体检 #27b）：纯函数，单测在 scripts/retryable.test.mjs。
// 4xx 是请求本身不对（文件太大、类型不收、上传编号过期、没登录），再发一模一样的也是同样的结果，直接报给人；
// 408（请求超时）、429（太频繁）和 5xx、断网（没有响应）才再试。

/** 错误里的 HTTP 状态码；没有响应（断网、超时、被取消）是 0 */
export function statusOf(e: unknown): number {
  const s: unknown = (e as { response?: { status?: unknown } } | null)?.response?.status;
  return typeof s === 'number' && Number.isFinite(s) ? s : 0;
}

export function retryable(e: unknown): boolean {
  const s: number = statusOf(e);
  if (s >= 400 && s < 500) return s === 408 || s === 429;
  return true;
}
