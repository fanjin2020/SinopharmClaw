import { afterEach, expect, rs, test } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import { RuntimePreferencesForm } from "@/components/workspace/settings/runtime-preferences";
import { zhCN } from "@/core/i18n/locales/zh-CN";
import {
  getRuntimePreferences,
  saveRuntimePreferences,
} from "@/core/settings/runtime-preferences";

rs.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "account-owner" } }),
}));
rs.mock("@/core/i18n/hooks", () => ({ useI18n: () => ({ t: zhCN }) }));
rs.mock("sonner", () => ({ toast: { success: rs.fn(), error: rs.fn() } }));
rs.mock("@/core/settings/runtime-preferences", () => ({
  getRuntimePreferences: rs.fn(),
  saveRuntimePreferences: rs.fn(),
  runtimePreferencesKey: (id: string) => ["runtime-preferences", id],
}));

afterEach(() => {
  cleanup();
  rs.clearAllMocks();
});

test("per-turn limits use the server ceiling and save just the edited options", async () => {
  rs.mocked(getRuntimePreferences).mockResolvedValue({
    settings: {
      run_max_steps: null,
      run_timeout_seconds: null,
      skill_context_kib: 24,
      chat_history_turns: 2,
    },
    limits: {
      max_steps: 2000,
      default_steps: 1000,
      max_timeout_seconds: 3600,
      max_skill_context_kib: 128,
      max_history_turns: 50,
    },
  });
  rs.mocked(saveRuntimePreferences).mockResolvedValue(undefined);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <RuntimePreferencesForm section="run" />
    </QueryClientProvider>,
  );

  const steps = await screen.findByLabelText("最大执行步数");
  const timeout = screen.getByLabelText("单轮最长运行时间（秒）");
  const save = screen.getByRole("button", { name: "保存配置" });
  fireEvent.change(steps, { target: { value: "2001" } });
  fireEvent.click(save);
  expect(steps.getAttribute("aria-invalid")).toBe("true");
  expect(saveRuntimePreferences).not.toHaveBeenCalled();

  fireEvent.change(steps, { target: { value: "1500" } });
  fireEvent.change(timeout, { target: { value: "90" } });
  fireEvent.click(save);
  await waitFor(() =>
    expect(saveRuntimePreferences).toHaveBeenCalledWith("account-owner", {
      run_max_steps: 1500,
      run_timeout_seconds: 90,
    }),
  );
});
