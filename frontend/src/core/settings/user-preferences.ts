import { useEffect } from "react";

import { fetch as apiFetch } from "@/core/api/fetcher";
import { getBackendBaseURL } from "@/core/config";
import type { Locale } from "@/core/i18n/locale";

import { safeLocalStorage, type LocalSettings } from "./local";
import {
  parsePreferences,
  PreferencesSync,
  type Preferences,
} from "./preferences-sync";
import { activatePreferences } from "./store";

const PREFIX = "deerflow.preferences.";

// 使用者所读的 UI 语言 SinopharmClaw,由 I18nProvider 报告。
// 电话网关已排定任务的单词 IM 账户中的通知 `locale`
// 优先级，因此运行中的优先级保持该优先级与该值相等
// (参见 `startUserPreferences`).
let uiLocale: Locale | null = null;
const uiLocaleListeners = new Set<() => void>();

/** 记录 UI 语言。在账户的不同时，一个签名的会话将其保存为 `locale`。 */
export function reportUiLocale(locale: Locale) {
  if (uiLocale === locale) return;
  uiLocale = locale;
  for (const listener of uiLocaleListeners) listener();
}

/**
 * 保持账户的 `locale` 偏好与 UI 语言相等:由
 * I18nProvider 调用其当前语言(初始cookie/
 * 浏览器语言和每个开关),只有有会话认证的签名会话才能写出;
 * 自动失效的“不”字段被发送，网关则被退回到
 * `channel_connections.notification_locale`。
 * 失败在背景中重复，与其他首选项一样，永远不会浮出水面。
 */
export function useSyncLocalePreference(locale: Locale) {
  useEffect(() => {
    reportUiLocale(locale);
  }, [locale]);
}

function readJSON(read: () => string | null): Preferences {
  try {
    return parsePreferences(JSON.parse(read() ?? "{}"));
  } catch {
    return {};
  }
}

export function preferencesFromSettings(settings: LocalSettings): Preferences {
  return {
    notification_enabled: settings.notification.enabled,
    model_name: settings.context.model_name ?? null,
    mode: settings.context.mode ?? null,
    reasoning_effort: settings.context.reasoning_effort ?? null,
  };
}

/** 网络生命周期被附着在经过认证的工作空间上，从不渲染。 */
export function startUserPreferences(userId: string) {
  const key = `${PREFIX}${userId}`;
  // sessionStorage 是标签本地化的。 兄弟姐妹标签不能覆盖我们的发件箱。
  const outbox = `${key}.pending`;
  const abort = new AbortController();
  let stopped = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let retryMs = 1000;
  let flushing = false;
  const request = async (method: "GET" | "PATCH", value?: Preferences) => {
    const response = await apiFetch(
      `${getBackendBaseURL()}/api/v1/auth/preferences`,
      {
        method,
        headers: {
          "Content-Type": "application/json",
          "X-Expected-User-Id": userId,
        },
        body: value ? JSON.stringify(value) : undefined,
        signal: AbortSignal.any([abort.signal, AbortSignal.timeout(15000)]),
        cache: "no-store",
      },
    );
    if (response.status === 409 || response.status === 403) {
      // 饼干可以在 useAuth 更新前在另一个分页中切换账户。
      // 保留这个账户的发包箱， 但从来没有在新身份下重新尝试它。
      stop();
    }
    if (!response.ok)
      throw new Error(`Preferences request failed: ${response.status}`);
    return response;
  };
  let apply: (value: Preferences) => void = () => undefined;
  // 账户目前持有什么(确认加待编辑),服务器的
  // 复制是否至少读过一次，以及网关是否知道
  // `locale` 的偏好(一个更老的拒绝未知
  // 字段，它会让出箱中的其他偏好都保留编辑).
  let effective: Preferences = {};
  let remoteLoaded = false;
  let localeSupported = false;
  // 本次会话最后一次与账户对账的 UI 语言。
  let syncedLocale: Locale | null = null;
  const syncLocale = () => {
    if (stopped || !remoteLoaded || !localeSupported || uiLocale === null)
      return;
    // 每会(先读后)和每语言开关一次。
    // 后一读会显示另一个设备的语言
    // 不回写，因此不同语言的两个设
    // 备不会在每一个焦点上相覆盖。
    if (syncedLocale === uiLocale) return;
    syncedLocale = uiLocale;
    if (effective.locale === uiLocale) return;
    sync.edit({ locale: uiLocale });
    wake();
  };
  const cached = readJSON(() => safeLocalStorage.getItem(key));
  const pending = readJSON(() => window.sessionStorage.getItem(outbox));
  const sync = new PreferencesSync(
    {
      read: async () => {
        const body: unknown = await (await request("GET")).json();
        localeSupported =
          typeof body === "object" &&
          body !== null &&
          Object.hasOwn(body, "locale");
        remoteLoaded = true;
        return parsePreferences(body);
      },
      patch: async (value) => {
        await request("PATCH", value);
      },
      saveConfirmed: (value) => {
        const serialized = JSON.stringify(value);
        if (safeLocalStorage.getItem(key) !== serialized)
          safeLocalStorage.setItem(key, serialized);
      },
      apply: (value) => {
        effective = value;
        apply(value);
        // 第一篇后读作:如果账户有差异，则保留 UI 语言。
        syncLocale();
      },
      savePending: (value) => {
        try {
          window.sessionStorage.setItem(outbox, JSON.stringify(value));
        } catch {}
      },
    },
    cached,
    pending,
  );

  const wake = () => {
    if (stopped || flushing) return;
    clearTimeout(timer);
    flushing = true;
    void sync
      .flush()
      .then(() => {
        retryMs = 1000;
      })
      .catch(() => {
        if (stopped) return;
        timer = setTimeout(wake, retryMs);
        retryMs = Math.min(retryMs * 2, 30000);
      })
      .finally(() => {
        flushing = false;
      });
  };
  const detach = activatePreferences(
    { ...cached, ...pending },
    (before, after) => {
      const oldValue = preferencesFromSettings(before);
      const newValue = preferencesFromSettings(after);
      const changes = Object.fromEntries(
        Object.entries(newValue).filter(
          ([field, value]) => oldValue[field as keyof Preferences] !== value,
        ),
      );
      if (Object.keys(changes).length) {
        sync.edit(parsePreferences(changes));
        wake();
      }
    },
  );
  apply = detach.apply;
  const onStorage = (event: StorageEvent) => {
    if (event.key === key || event.key === null) wake();
  };
  function stop() {
    if (stopped) return;
    stopped = true;
    clearTimeout(timer);
    abort.abort();
    sync.stop();
    detach.stop();
    window.removeEventListener("focus", wake);
    window.removeEventListener("online", wake);
    window.removeEventListener("storage", onStorage);
    uiLocaleListeners.delete(syncLocale);
  }
  window.addEventListener("focus", wake);
  window.addEventListener("online", wake);
  window.addEventListener("storage", onStorage);
  uiLocaleListeners.add(syncLocale);
  wake();
  return stop;
}
