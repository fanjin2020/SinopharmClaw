import { afterEach, describe, expect, it, rs } from "@rstest/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { AgentCapabilitySelection } from "@/components/workspace/agents/agent-capability-selection";
import { enUS } from "@/core/i18n/locales/en-US";

const { useAgentToolGroups } = rs.hoisted(() => ({
  useAgentToolGroups: rs.fn(),
}));
rs.mock("@/core/agents", () => ({ useAgentToolGroups }));
rs.mock("@/core/capabilities/hooks", () => ({
  useCapabilityInstallations: () => ({
    data: {
      items: [
        {
          id: "stats",
          name: "HR estimates",
          reference: "stats",
          installed: true,
        },
        {
          id: "p",
          name: "payroll-report",
          reference: "payroll-report",
          category: "public",
          description: "薪酬统计",
          installed: true,
          enabled: true,
        },
        {
          id: "v3",
          name: "hr-v3",
          reference: "hr-v3",
          category: "custom",
          description: "人力报告",
          installed: true,
          enabled: true,
        },
        {
          id: "off",
          name: "stopped",
          reference: "stopped",
          installed: true,
          enabled: false,
        },
      ],
    },
    isLoading: false,
    isError: false,
  }),
}));
rs.mock("@/core/i18n/hooks", () => ({
  useI18n: () => ({ locale: "en-US", t: enUS }),
}));

afterEach(() => {
  cleanup();
  useAgentToolGroups.mockReset();
});

function selection(onToolGroupsChange = rs.fn()) {
  return (
    <AgentCapabilitySelection
      plugins={null}
      skills={null}
      toolGroups={["web", "legacy-tools"]}
      onPluginsChange={rs.fn()}
      onSkillsChange={rs.fn()}
      onToolGroupsChange={onToolGroupsChange}
    />
  );
}

it("requires an explicit skill selection for a database agent", () => {
  const onSkillsChange = rs.fn();
  render(
    <AgentCapabilitySelection
      databaseBound
      plugins={null}
      skills={null}
      toolGroups={null}
      onPluginsChange={rs.fn()}
      onSkillsChange={onSkillsChange}
      onToolGroupsChange={rs.fn()}
    />,
  );
  expect(screen.queryByText("Use all enabled")).toBeNull();
  expect(screen.queryByText("MCP plugins")).toBeNull();
  fireEvent.click(screen.getByLabelText("HR estimates"));
  expect(onSkillsChange).toHaveBeenCalledWith(["stats"]);
});

describe("tool-group catalog availability", () => {
  it.each([
    { state: "loading", isLoading: true, error: null },
    { state: "failed", isLoading: false, error: new Error("Load failed") },
  ])("keeps saved groups neutral and removable when $state", (query) => {
    useAgentToolGroups.mockReturnValue({ toolGroups: [], ...query });
    const onChange = rs.fn();
    render(selection(onChange));

    for (const name of ["web", "legacy-tools"]) {
      const checkbox = screen.getByLabelText<HTMLInputElement>(name);
      expect(checkbox.checked).toBe(true);
      expect(checkbox.disabled).toBe(false);
    }
    expect(screen.queryByText(/\(unavailable\)/)).toBeNull();
    if (query.isLoading) {
      expect(screen.getByText(enUS.common.loading)).toBeTruthy();
    } else {
      expect(screen.getByRole("alert").textContent).toBe(
        enUS.agents.settingsToolGroupsLoadFailed,
      );
    }

    fireEvent.click(screen.getByLabelText("legacy-tools"));
    expect(onChange).toHaveBeenCalledWith(["web"]);
  });

  it("marks only missing groups unavailable after a successful load", () => {
    useAgentToolGroups.mockReturnValue({
      toolGroups: ["web"],
      isLoading: false,
      error: null,
    });
    const onChange = rs.fn();
    render(selection(onChange));

    expect(screen.getByLabelText<HTMLInputElement>("web").checked).toBe(true);
    const missing = screen.getByLabelText<HTMLInputElement>(
      "legacy-tools (unavailable)",
    );
    expect(missing.checked).toBe(true);
    fireEvent.click(missing);
    expect(onChange).toHaveBeenCalledWith(["web"]);
  });

  it("updates availability after loading without changing the selection", () => {
    useAgentToolGroups.mockReturnValue({
      toolGroups: [],
      isLoading: true,
      error: null,
    });
    const onChange = rs.fn();
    const { rerender } = render(selection(onChange));
    expect(screen.getByLabelText("legacy-tools")).toBeTruthy();

    useAgentToolGroups.mockReturnValue({
      toolGroups: ["web"],
      isLoading: false,
      error: null,
    });
    rerender(selection(onChange));

    expect(screen.getByLabelText<HTMLInputElement>("web").checked).toBe(true);
    expect(
      screen.getByLabelText<HTMLInputElement>("legacy-tools (unavailable)")
        .checked,
    ).toBe(true);
    expect(onChange).not.toHaveBeenCalled();
  });
});

it("按说明定位个人和内置技能，筛选后勾选不丢失已有绑定", () => {
  const change = rs.fn();
  render(
    <AgentCapabilitySelection
      databaseBound
      plugins={null}
      skills={["stats", "hr-v3"]}
      toolGroups={null}
      onPluginsChange={rs.fn()}
      onSkillsChange={change}
      onToolGroupsChange={rs.fn()}
    />,
  );
  const search = screen.getByRole("searchbox", { name: "Search skills" });
  expect(screen.getAllByRole("checkbox")[0]?.getAttribute("aria-label")).toBe(
    "hr-v3",
  );
  expect(screen.getByLabelText<HTMLInputElement>(/stopped/).disabled).toBe(
    true,
  );
  fireEvent.change(search, { target: { value: "薪酬" } });
  expect(screen.queryByLabelText("hr-v3")).toBeNull();
  fireEvent.click(screen.getByLabelText("payroll-report"));
  expect(change).toHaveBeenCalledWith(["stats", "hr-v3", "payroll-report"]);
});
