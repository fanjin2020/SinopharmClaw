import { afterEach, expect, test, rs } from "@rstest/core";
import { cleanup, render, screen } from "@testing-library/react";

import { SettingsDialog } from "@/components/workspace/settings/settings-dialog";
import { enUS } from "@/core/i18n/locales/en-US";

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
