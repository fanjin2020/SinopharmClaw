import { afterEach, expect, test, rs } from "@rstest/core";
import { cleanup, render, screen } from "@testing-library/react";

import { SettingsDialog } from "@/components/workspace/settings/settings-dialog";
import { enUS } from "@/core/i18n/locales/en-US";

const auth = rs.hoisted(() => ({ role: "admin" }));
rs.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "test", system_role: auth.role } }),
}));
rs.mock("@/components/workspace/settings/appearance-settings-page", () => ({
  AppearanceSettingsPage: () => <p>Appearance</p>,
}));
rs.mock("@/core/i18n/hooks", () => ({ useI18n: () => ({ t: enUS }) }));
rs.mock("@/components/workspace/settings/model-settings-page", () => ({
  ModelSettingsPage: () => <p>Model settings section</p>,
}));

afterEach(cleanup);

test("settings still opens its requested section and offers neither account entry", async () => {
  render(<SettingsDialog open defaultSection="models" />);
  await screen.findByText("Model settings section");
  expect(screen.queryByRole("button", { name: enUS.account.title })).toBeNull();
  expect(
    screen.queryByRole("button", { name: enUS.administration.users.title }),
  ).toBeNull();
  expect(
    screen.queryByRole("button", {
      name: enUS.administration.organization.title,
    }),
  ).toBeNull();
});

test("普通账号不展示模型和运行限制，也不能通过默认页参数打开", () => {
  auth.role = "user";
  render(<SettingsDialog open defaultSection="models" />);
  expect(
    screen.queryByRole("button", { name: enUS.settings.sections.models }),
  ).toBeNull();
  expect(
    screen.queryByRole("button", { name: enUS.runtimePreferences.run.title }),
  ).toBeNull();
  expect(screen.queryByText("Model settings section")).toBeNull();
  auth.role = "admin";
});
test("分级管理员可以进入个人模型设置", async () => {
  auth.role = "regional_admin";
  render(<SettingsDialog open defaultSection="models" />);
  expect(await screen.findByText("Model settings section")).toBeTruthy();
  auth.role = "admin";
});
