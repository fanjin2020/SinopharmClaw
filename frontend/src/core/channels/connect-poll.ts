import type { ChannelConnection, ChannelProviderId } from "./types";

export const CONNECT_POLL_INTERVAL_MS = 2000;
// 回退后端响应省略或被子 `expires_in` 时使用
// 的绑定窗口，因此非无限值永远不能产生无约束的民意调查环。
const DEFAULT_CONNECT_EXPIRES_S = 600;

export interface ConnectPollHandle {
  cancel: () => void;
}

export interface ConnectPollOptions {
  provider: ChannelProviderId;
  expiresInSeconds: number;
  /** 获取最新的连接——用于"连接"的单一的真理源。 */
  fetchConnections: () => Promise<ChannelConnection[]>;
  /** 当提供方连接决定"连接"时，就被一次被点燃了。 */
  onConnected: () => void;
  intervalMs?: number;
  now?: () => number;
}

/**
 * 将连接端点排入到给定的提供方报告 `connected`
 * 或绑定窗口起落。返回一个控件，其 `cancel()`
 * 会阻止循环(用来去除重复的连接并清理出卸载)。
 *
 * 仅对连接端点进行民意调查。 `onConnected`
 * 让呼叫者刷新得到的提供方在绑定地块
 * 时精确声明一次，而不是在每分点上取出两个端点。
 */
export function startConnectionPoll(
  options: ConnectPollOptions,
): ConnectPollHandle {
  const {
    provider,
    expiresInSeconds,
    fetchConnections,
    onConnected,
    intervalMs = CONNECT_POLL_INTERVAL_MS,
    now = Date.now,
  } = options;

  const expires =
    Number.isFinite(expiresInSeconds) && expiresInSeconds > 0
      ? expiresInSeconds
      : DEFAULT_CONNECT_EXPIRES_S;
  const deadline = now() + expires * 1000;

  let timer: ReturnType<typeof setTimeout> | undefined;
  let cancelled = false;

  const cancel = () => {
    cancelled = true;
    if (timer !== undefined) {
      clearTimeout(timer);
      timer = undefined;
    }
  };

  const schedule = () => {
    timer = setTimeout(() => {
      timer = undefined;
      if (cancelled) {
        return;
      }
      void fetchConnections()
        .then((connections) => {
          if (cancelled) {
            return;
          }
          const connected = connections.some(
            (item) => item.provider === provider && item.status === "connected",
          );
          if (connected) {
            onConnected();
            return;
          }
          if (now() < deadline) {
            schedule();
          }
        })
        .catch(() => {
          if (!cancelled && now() < deadline) {
            schedule();
          }
        });
    }, intervalMs);
  };

  schedule();
  return { cancel };
}
