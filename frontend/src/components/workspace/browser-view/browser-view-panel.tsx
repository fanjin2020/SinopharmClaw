"use client";

import {
  ArrowLeftIcon,
  ArrowRightIcon,
  GlobeIcon,
  Loader2Icon,
  MonitorIcon,
  RadioIcon,
  XIcon,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";

import { ConversationEmptyState } from "@/components/ai-elements/conversation";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { resolveArtifactURL } from "@/core/artifacts/utils";
import { useI18n } from "@/core/i18n/hooks";
import { isIMEComposing } from "@/lib/ime";
import { cn } from "@/lib/utils";

import { navigateBrowser } from "./api";
import { useMaybeBrowserView } from "./context";
import { decideBrowserKeyInput } from "./keyboard";
import { type BrowserInputEvent, useBrowserStream } from "./use-browser-stream";

export function BrowserViewPanel({
  threadId,
  className,
}: {
  threadId: string;
  className?: string;
}) {
  const { t } = useI18n();
  const browserView = useMaybeBrowserView();
  const frame = browserView?.latestFrame ?? null;
  const imageUrl = frame
    ? resolveArtifactURL(frame.screenshot, threadId)
    : null;

  const [urlInput, setUrlInput] = useState(frame?.url ?? "");
  const [navigating, setNavigating] = useState(false);
  const [live, setLive] = useState(true);
  const [lastLiveUrl, setLastLiveUrl] = useState<string | null>(null);
  const [liveFallback, setLiveFallback] = useState<{
    frameUrl: string;
    url?: string;
  } | null>(null);

  const streamSeedUrl = lastLiveUrl ?? liveFallback?.url ?? frame?.url;
  const handleNavRejected = useCallback(
    (url: string | undefined, message: string | undefined) => {
      setNavigating(false);
      toast.error(
        message?.replace(/^Error:\s*/i, "") ??
          `Cannot open ${url ?? "that URL"}`,
      );
    },
    [],
  );
  const { status, closedReason, frameUrl, liveUrl, sendInput } =
    useBrowserStream(threadId, live, streamSeedUrl, handleNavRejected);
  const panelRef = useRef<HTMLDivElement | null>(null);
  const surfaceRef = useRef<HTMLImageElement | null>(null);
  const stageRef = useRef<HTMLDivElement | null>(null);
  // True,而用户正在积极编辑 URL 栏，所以背景活-
  const [urlEditing, setUrlEditing] = useState(false);
  // 处理活式自旋器超时，以便可以在倒地后被清除出
  // 出出舱/再导航 setState 而不再开火。
  const navSpinnerTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (navSpinnerTimerRef.current !== null) {
        window.clearTimeout(navSpinnerTimerRef.current);
      }
    };
  }, []);

  // 仅当流或截图实际变化时同步地址，避免新帧覆盖正在编辑的文本。
  const [previous, setPrevious] = useState({
    threadId,
    frameUrl: null as string | null,
    liveUrl: null as string | null,
    live,
    screenshot: frame?.screenshot,
    url: frame?.url,
  });
  if (
    previous.threadId !== threadId ||
    previous.frameUrl !== frameUrl ||
    previous.liveUrl !== liveUrl ||
    previous.live !== live ||
    previous.screenshot !== frame?.screenshot ||
    previous.url !== frame?.url
  ) {
    setPrevious({
      threadId,
      frameUrl,
      liveUrl,
      live,
      screenshot: frame?.screenshot,
      url: frame?.url,
    });
    const changed = previous.threadId !== threadId;
    const newScreenshot =
      frame?.screenshot && previous.screenshot !== frame.screenshot;
    const fallback = changed || newScreenshot ? null : liveFallback;
    const fresh = frameUrl && (changed || previous.frameUrl !== frameUrl);
    if (fresh) {
      setLiveFallback({
        frameUrl,
        url:
          liveUrl ??
          fallback?.url ??
          (changed ? frame?.url : urlInput || frame?.url),
      });
    } else if (fallback && live && liveUrl && liveUrl !== fallback.url) {
      setLiveFallback({ ...fallback, url: liveUrl });
    } else if (!fallback) setLiveFallback(null);
    if (changed) {
      setLastLiveUrl(null);
      setUrlEditing(false);
      setUrlInput(frame?.url ?? "");
      setNavigating(false);
    } else if (
      live &&
      liveUrl &&
      (liveUrl !== previous.liveUrl || !previous.live)
    ) {
      setLastLiveUrl(liveUrl);
      if (!urlEditing) setUrlInput(liveUrl === "about:blank" ? "" : liveUrl);
      setNavigating(false);
    } else if (!urlEditing && (!live || (!liveUrl && !urlInput))) {
      setUrlInput(fallback?.url ?? frame?.url ?? "");
    }
  }

  const handleNavigate = async () => {
    const target = urlInput.trim();
    if (!target) {
      return;
    }
    const normalized = /^https?:\/\//i.test(target)
      ? target
      : `https://${target}`;

    // 在活模式下， 将流出页面直接引导到套接字上。 屏幕播
    // 放流持续地运行， 因此没有单一的“ 干” 框可关闭密
    // 钥 —— 显示重装自旋器以显示一个简短窗口， 这样用
    // 户可以得到导航实际得到的明确反馈。 同时同步 URL
    // 立即到任何地方(URL 栏、设备壳标签、持续框)。
    if (live) {
      sendInput({ type: "navigate", url: normalized });
      setUrlInput(normalized);
      setUrlEditing(false);
      setLiveFallback((prev) => (prev ? { ...prev, url: normalized } : prev));
      setNavigating(true);
      if (navSpinnerTimerRef.current !== null) {
        window.clearTimeout(navSpinnerTimerRef.current);
      }
      navSpinnerTimerRef.current = window.setTimeout(() => {
        navSpinnerTimerRef.current = null;
        setNavigating(false);
      }, 1200);
      return;
    }

    if (navigating) {
      return;
    }
    setNavigating(true);
    try {
      const result = await navigateBrowser(threadId, normalized);
      if (result.screenshot) {
        setLiveFallback(null);
        browserView?.pushFrame({
          screenshot: result.screenshot,
          url: result.url,
          title: result.title,
        });
      } else {
        setUrlInput(result.url);
        toast.warning("Navigated, but no screenshot could be captured.");
      }
      browserView?.openPanel();
    } catch (error) {
      toast.error(error instanceof Error ? error.message : String(error));
    } finally {
      setNavigating(false);
    }
  };

  const normalizedPoint = useCallback(
    (
      clientX: number,
      clientY: number,
      options?: { fallbackToCenter?: boolean },
    ): { nx: number; ny: number } | null => {
      const el = surfaceRef.current;
      if (!el) {
        return null;
      }
      const rect = el.getBoundingClientRect();
      const natW = el.naturalWidth;
      const natH = el.naturalHeight;
      if (!rect.width || !rect.height || !natW || !natH) {
        return null;
      }
      // 框架用对象容器绘制: 缩放到相配和相中，
      // 所以当面板和远程视图端口的方面有差异时，
      // 就会有信箱栏。 将指针与实际内容框相映射。
      const scale = Math.min(rect.width / natW, rect.height / natH);
      const contentW = natW * scale;
      const contentH = natH * scale;
      const offX = (rect.width - contentW) / 2;
      const offY = (rect.height - contentH) / 2;
      const px = clientX - rect.left - offX;
      const py = clientY - rect.top - offY;
      if (px < 0 || py < 0 || px > contentW || py > contentH) {
        if (options?.fallbackToCenter) {
          return { nx: 0.5, ny: 0.5 };
        }
        return null;
      }
      return { nx: px / contentW, ny: py / contentH };
    },
    [],
  );

  const forwardMouse = (
    type: Extract<BrowserInputEvent, { nx: number }>["type"],
    event: React.MouseEvent<HTMLImageElement>,
  ) => {
    if (!live) {
      return;
    }
    const point = normalizedPoint(event.clientX, event.clientY);
    if (point) {
      sendInput({ type, ...point });
    }
  };

  const liveFailureMessage =
    live && closedReason
      ? closedReason === "handshake_timeout"
        ? t.browserStream.handshakeTimeout
        : t.browserStream.connectionFailed
      : null;
  const liveActive = live && status === "open";
  const liveConnecting = live && status === "connecting";
  const displayUrl = live
    ? (frameUrl ?? liveFallback?.frameUrl ?? imageUrl)
    : (liveFallback?.frameUrl ?? imageUrl);

  // React 注册为被动收听者 onWheel,所以
  // preventDefault 忽略了，而轮子会滚动主机聊天页。
  // 将一个本地的，非被动的收听者固定在常挂起的舞台上("img"
  // 在活地初开时可能还不存在),因此滚动会被保存在远程页面内。
  useEffect(() => {
    const el = stageRef.current;
    if (!el || !liveActive) {
      return;
    }
    let wheelFrame: number | null = null;
    let pendingDx = 0;
    let pendingDy = 0;
    let pendingPoint: { nx: number; ny: number } | null = null;

    const browserWheelDelta = (pixels: number) => {
      return Math.abs(pixels) < 0.25 ? 0 : pixels * 2;
    };

    const flushWheel = () => {
      wheelFrame = null;
      const dx = browserWheelDelta(pendingDx);
      const dy = browserWheelDelta(pendingDy);
      const point = pendingPoint;
      pendingDx = 0;
      pendingDy = 0;
      pendingPoint = null;
      if (dx || dy) {
        sendInput({ type: "wheel", dx, dy, ...(point ?? {}) });
      }
    };

    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      event.stopPropagation();
      // 规范化 deltaMode (行/页~像素),
      // 再批出一款动画框架的三角洲。 小2x增益保持
      // 了触摸板手势响应，而不会回落到跳跃的大步行为。
      const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 800 : 1;
      pendingDx += event.deltaX * unit;
      pendingDy += event.deltaY * unit;
      const point = normalizedPoint(event.clientX, event.clientY, {
        fallbackToCenter: true,
      });
      if (point) {
        pendingPoint = point;
      }
      wheelFrame ??= window.requestAnimationFrame(flushWheel);
    };
    el.addEventListener("wheel", onWheel, {
      capture: true,
      passive: false,
    });
    return () => {
      el.removeEventListener("wheel", onWheel, { capture: true });
      if (wheelFrame !== null) {
        window.cancelAnimationFrame(wheelFrame);
      }
    };
  }, [liveActive, normalizedPoint, sendInput]);

  return (
    <div
      ref={panelRef}
      className={cn(
        "bg-background relative flex flex-col",
        "size-full",
        className,
      )}
      tabIndex={live ? 0 : undefined}
      onKeyDown={(event) => {
        const target = event.target;
        const editableTarget =
          target instanceof HTMLInputElement ||
          target instanceof HTMLTextAreaElement ||
          (target instanceof HTMLElement && target.isContentEditable);
        const input = decideBrowserKeyInput({
          live,
          editableTarget,
          composing: isIMEComposing(event),
          key: event.key,
          metaKey: event.metaKey,
          ctrlKey: event.ctrlKey,
          shiftKey: event.shiftKey,
          altKey: event.altKey,
        });
        if (!input) {
          return;
        }
        sendInput(input);
        event.preventDefault();
        event.stopPropagation();
      }}
    >
      <header className="flex shrink-0 items-center gap-2 border-b px-3 py-2">
        <MonitorIcon className="size-4 shrink-0" />
        <span className="shrink-0 text-sm font-medium">Browser</span>
        <div className="flex shrink-0 items-center">
          <Button
            size="icon-sm"
            variant="ghost"
            className="shrink-0"
            disabled={!live}
            onClick={() => sendInput({ type: "back" })}
            title="Back"
          >
            <ArrowLeftIcon />
          </Button>
          <Button
            size="icon-sm"
            variant="ghost"
            className="shrink-0"
            disabled={!live}
            onClick={() => sendInput({ type: "forward" })}
            title="Forward"
          >
            <ArrowRightIcon />
          </Button>
        </div>
        <form
          className="relative flex min-w-0 flex-1 items-center"
          onSubmit={(event) => {
            event.preventDefault();
            void handleNavigate();
          }}
        >
          <GlobeIcon className="text-muted-foreground pointer-events-none absolute left-2 size-3.5" />
          <Input
            value={urlInput}
            onChange={(event) => {
              setUrlEditing(true);
              setUrlInput(event.target.value);
            }}
            onFocus={(event) => {
              setUrlEditing(true);
              event.currentTarget.select();
            }}
            onBlur={() => {
              setUrlEditing(false);
            }}
            onKeyDown={(event) => {
              // 保持浏览器选择-全/复制/剪接/粘贴在 URL
              // 栏内工作。阻止面板+全局快捷处理器吞入。
              event.stopPropagation();
            }}
            placeholder="Enter a URL and press Enter"
            spellCheck={false}
            autoComplete="off"
            className="h-8 pl-7 text-xs"
          />
          {navigating && (
            <Loader2Icon className="text-muted-foreground absolute right-2 size-3.5 animate-spin" />
          )}
        </form>
        <Button
          size="sm"
          variant={live ? "default" : "ghost"}
          className="shrink-0 gap-1"
          onClick={() => setLive((prev) => !prev)}
          title={live ? "Stop live control" : "Take live control"}
        >
          <RadioIcon className="size-3.5" />
          {live && status !== "open"
            ? status === "closed"
              ? t.browserStream.disconnected
              : t.browserStream.connecting
            : "Live"}
        </Button>
        <Button
          size="icon-sm"
          variant="ghost"
          className="shrink-0"
          onClick={() => {
            setLive(false);
            browserView?.close();
          }}
        >
          <XIcon />
        </Button>
      </header>
      <main className="relative flex min-h-0 grow flex-col overflow-hidden bg-neutral-950">
        {liveFailureMessage && (
          <p
            role="status"
            className="bg-background shrink-0 border-b px-3 py-2 text-xs"
          >
            {liveFailureMessage}
          </p>
        )}
        <div
          ref={stageRef}
          className="relative min-h-0 grow bg-neutral-900"
          onMouseDown={() => {
            panelRef.current?.focus({ preventScroll: true });
          }}
        >
          {displayUrl ? (
            <img
              ref={surfaceRef}
              className="absolute inset-0 h-full w-full cursor-default object-contain object-center"
              src={displayUrl}
              alt={frame?.title ?? "Browser view"}
              draggable={false}
              onClick={(event) => forwardMouse("click", event)}
            />
          ) : (
            <ConversationEmptyState
              className="absolute inset-0 m-auto h-fit"
              icon={<MonitorIcon />}
              title={
                liveFailureMessage
                  ? t.browserStream.disconnected
                  : live
                    ? "Connecting to live browser…"
                    : "No browser activity yet"
              }
              description={
                liveFailureMessage
                  ? ""
                  : live
                    ? "Waiting for the first live frame."
                    : "Enter a URL above or let the agent browse — the live view will appear here."
              }
            />
          )}
          {(navigating || liveConnecting) && displayUrl && (
            <div className="absolute inset-0 flex items-center justify-center bg-white/40 backdrop-blur-[1px]">
              <Loader2Icon className="text-muted-foreground size-8 animate-spin" />
            </div>
          )}
        </div>
      </main>
    </div>
  );
}
