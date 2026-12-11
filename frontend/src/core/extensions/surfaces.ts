import type { PluginSurface, SurfaceContext } from "./contracts";

/** Shadow DOM 的瞄准镜样式，不是权限:包是管理员信任的代码。 */
export function mountSurface(
  container: HTMLElement,
  surface: PluginSurface,
  context: Omit<SurfaceContext, "signal" | "openConversation"> & {
    openConversation?: (threadId: string, signal: AbortSignal) => Promise<void>;
  },
  onError: () => void,
) {
  const abort = new AbortController();
  const shadow =
    container.shadowRoot ?? container.attachShadow({ mode: "open" });
  const root = document.createElement("div");
  shadow.replaceChildren(root);
  let controller: { dispose: () => void } | undefined;
  const cleanup = () => {
    if (abort.signal.aborted) return;
    abort.abort();
    try {
      controller?.dispose();
    } catch {
      /* 包含插件清理失败。 */
    }
    root.remove();
  };
  try {
    controller = surface.mount(root, {
      ...context,
      signal: abort.signal,
      openConversation: context.openConversation
        ? async (threadId) => {
            abort.signal.throwIfAborted();
            await context.openConversation!(threadId, abort.signal);
          }
        : undefined,
      async callBackend(action, payload) {
        abort.signal.throwIfAborted();
        const result = await context.callBackend(action, payload);
        abort.signal.throwIfAborted();
        return result;
      },
    });
    if (typeof controller?.dispose !== "function")
      throw new Error("Invalid surface controller");
  } catch {
    cleanup();
    onError();
  }
  return cleanup;
}
