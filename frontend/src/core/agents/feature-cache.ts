// 仅记录服务器的功能开关，账号能看到哪些智能体始终由网关按当前权限决定。
const AGENTS_API_ENABLED_KEY = "deerflow.features.agents_api";

function isBrowser(): boolean {
  return typeof window !== "undefined";
}

// 其他标签页确认了新的开关值时，当前页可以更新备用值。
export function subscribeAgentsApiEnabled(notify: () => void) {
  const onStorage = (event: StorageEvent) => {
    if (event.key === null || event.key === AGENTS_API_ENABLED_KEY) notify();
  };
  window.addEventListener("storage", onStorage);
  return () => window.removeEventListener("storage", onStorage);
}

/** 缓存不可读或格式异常时返回未定义，避免把故障误判为功能已关闭。 */
export function readCachedAgentsApiEnabled(): boolean | undefined {
  if (!isBrowser()) {
    return undefined;
  }
  try {
    const raw = window.localStorage.getItem(AGENTS_API_ENABLED_KEY);
    if (raw === "true") return true;
    if (raw === "false") return false;
  } catch {}
  return undefined;
}

export function writeCachedAgentsApiEnabled(value: boolean): void {
  if (!isBrowser()) {
    return;
  }
  try {
    window.localStorage.setItem(AGENTS_API_ENABLED_KEY, String(value));
  } catch {}
}

/** 实时结果优先。两者都未知时仍可尝试打开页面，由接口判定是否允许访问。 */
export function resolveAgentsApiEnabled(
  live: boolean | undefined,
  cached: boolean | undefined,
): boolean {
  return live ?? cached ?? true;
}
