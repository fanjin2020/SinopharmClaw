import { afterEach, beforeEach, expect, rs, test } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import OrganizationPage from "@/app/workspace/admin/organization/page";
import { OrganizationDirectory } from "@/components/workspace/administration/organization-directory";
import { useAuth } from "@/core/auth/AuthProvider";
import { enUS } from "@/core/i18n/locales/en-US";
import type * as OrganizationApi from "@/core/organization/api";
import {
  importOrganization,
  deleteOrganizationRecord,
  loadOrganizationDirectory,
  loadOrganizationFields,
  loadOrganizationRecord,
  loadOrganizationUnits,
  saveOrganizationRecord,
} from "@/core/organization/api";

rs.mock("@/core/auth/AuthProvider", () => ({ useAuth: rs.fn() }));
rs.mock("@/core/i18n/hooks", () => ({ useI18n: () => ({ t: enUS }) }));
rs.mock("@/core/organization/api", () => ({
  ...(rs.requireActual<typeof OrganizationApi>(
    "@/core/organization/api",
  ) as object),
  loadOrganizationUnits: rs.fn(),
  loadOrganizationDirectory: rs.fn(),
  loadOrganizationFields: rs.fn(),
  loadOrganizationRecord: rs.fn(),
  saveOrganizationRecord: rs.fn(),
  deleteOrganizationRecord: rs.fn(),
  importOrganization: rs.fn(),
}));

const text = enUS.administration;
const root = {
  id: "root",
  kind: "department" as const,
  name: "Example group",
  code: "00001",
  set_id: null,
  active: true,
  has_children: true,
};
const department = {
  id: "dept",
  kind: "department" as const,
  name: "Research department",
  code: "001",
  set_id: "S01",
  active: false,
  has_children: false,
};

function mount(view: React.ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(<QueryClientProvider client={client}>{view}</QueryClientProvider>);
}

beforeEach(() => {
  rs.mocked(useAuth).mockReturnValue({ user: { id: "viewer" } } as ReturnType<
    typeof useAuth
  >);
});

afterEach(() => {
  cleanup();
  rs.resetAllMocks();
});

test("the organization page loads branches and pages on demand", async () => {
  rs.mocked(loadOrganizationUnits)
    .mockResolvedValueOnce({ items: [root], next_offset: null })
    .mockResolvedValueOnce({ items: [department], next_offset: 1 })
    .mockResolvedValueOnce({ items: [], next_offset: null });
  mount(<OrganizationPage />);
  const disclosure = await screen.findByRole("button", {
    name: /Example group/,
  });
  expect(disclosure.getAttribute("aria-expanded")).toBe("false");
  expect(loadOrganizationUnits).toHaveBeenCalledTimes(1);

  fireEvent.click(disclosure);
  await screen.findByText(department.name);
  expect(disclosure.getAttribute("aria-expanded")).toBe("true");
  expect(screen.getByText(text.organization.inactive)).toBeTruthy();
  expect(loadOrganizationUnits).toHaveBeenCalledWith(
    root.id,
    0,
    expect.any(AbortSignal),
  );
  fireEvent.click(
    screen.getByRole("button", { name: text.organization.loadMore }),
  );
  await waitFor(() =>
    expect(loadOrganizationUnits).toHaveBeenCalledWith(
      root.id,
      1,
      expect.any(AbortSignal),
    ),
  );
});

test("department directory shows company and obtains results through server search and paging", async () => {
  rs.mocked(loadOrganizationDirectory).mockResolvedValue({
    items: [
      {
        ...department,
        company_name: "Example company",
        parent_name: "Head office",
      },
    ],
    next_offset: 50,
  });
  mount(<OrganizationDirectory kind="department" />);
  await screen.findByText("Example company");
  expect(screen.getByText("Head office")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: text.directory.next }));
  await waitFor(() =>
    expect(loadOrganizationDirectory).toHaveBeenCalledWith(
      "department",
      "",
      50,
      expect.any(AbortSignal),
      "",
    ),
  );

  fireEvent.change(
    screen.getByRole("searchbox", { name: text.directory.search }),
    { target: { value: "Example company" } },
  );
  fireEvent.click(screen.getByRole("button", { name: enUS.common.search }));
  await waitFor(() =>
    expect(loadOrganizationDirectory).toHaveBeenCalledWith(
      "department",
      "Example company",
      0,
      expect.any(AbortSignal),
      "",
    ),
  );
});

test("company maintenance imports through the shared endpoint and reloads the directory", async () => {
  rs.mocked(loadOrganizationDirectory).mockResolvedValue({
    items: [],
    next_offset: null,
  });
  rs.mocked(importOrganization).mockResolvedValue({
    companies: 1,
    departments: 0,
  });
  mount(<OrganizationDirectory kind="company" />);
  await screen.findByText(text.directory.empty);
  expect(loadOrganizationDirectory).toHaveBeenCalledWith(
    "company",
    "",
    0,
    expect.any(AbortSignal),
    "",
  );
  fireEvent.click(
    screen.getByRole("button", { name: text.importOrganization.title }),
  );
  const input = await screen.findByLabelText(text.importOrganization.file);
  const source =
    '{"companies":[{"spg_org_num":"00001","descr":"Group","eff_status":"A","id":9223372036854775807}],"departments":[]}';
  const file = Object.assign(new File([], "organization.json"), {
    text: async () => source,
  });
  fireEvent.change(input, { target: { files: [file] } });
  fireEvent.click(
    screen.getByRole("button", { name: text.importOrganization.submit }),
  );
  await screen.findByText("Processed 1 companies and 0 departments.");
  expect(importOrganization).toHaveBeenCalledWith(source);
  await waitFor(() =>
    expect(loadOrganizationDirectory).toHaveBeenCalledTimes(2),
  );
});

test("organization records can be inspected, edited and deleted independently", async () => {
  rs.mocked(loadOrganizationDirectory).mockResolvedValue({
    items: [
      {
        ...department,
        company_name: "Example company",
        parent_name: "Head office",
      },
    ],
    next_offset: null,
  });
  rs.mocked(loadOrganizationFields).mockResolvedValue([
    {
      name: "deptid",
      label: "Department ID",
      source_type: "VARCHAR2",
      length: 255,
      group: "basic",
      required: true,
      identity: true,
    },
    {
      name: "descr",
      label: "Department name",
      source_type: "VARCHAR2",
      length: 1000,
      group: "basic",
      required: true,
      identity: false,
    },
  ]);
  rs.mocked(loadOrganizationRecord).mockResolvedValue({
    id: "dept",
    fields: { deptid: "001", descr: department.name },
  });
  rs.mocked(saveOrganizationRecord).mockResolvedValue({
    id: "dept",
    fields: { deptid: "001", descr: "New name" },
  });
  rs.mocked(deleteOrganizationRecord).mockResolvedValue(undefined);
  mount(<OrganizationDirectory kind="department" />);
  await screen.findByText(department.name);

  fireEvent.click(
    screen.getByRole("button", { name: "View Research department" }),
  );
  await screen.findByRole("heading", { name: "View department" });
  await screen.findByText("Department ID");
  expect(loadOrganizationRecord).toHaveBeenCalledWith(
    "department",
    "dept",
    expect.any(AbortSignal),
  );
  fireEvent.click(
    screen.getAllByRole("button", { name: enUS.common.close })[0]!,
  );

  // 查看后发生一次同步，重新打开编辑页必须使用最新记录。
  rs.mocked(loadOrganizationRecord).mockResolvedValue({
    id: "dept",
    fields: { deptid: "001", descr: "Updated by sync" },
  });
  fireEvent.click(
    screen.getByRole("button", { name: "Edit Research department" }),
  );
  const code = await screen.findByLabelText("Department ID (deptid)");
  expect(code.hasAttribute("readonly")).toBe(true);
  expect(screen.getByDisplayValue("Updated by sync")).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Department name (descr)"), {
    target: { value: "New name" },
  });
  fireEvent.click(screen.getByRole("button", { name: enUS.common.save }));
  await screen.findByText(text.records.saved);
  expect(saveOrganizationRecord).toHaveBeenCalledWith(
    "department",
    { descr: "New name" },
    "dept",
  );

  fireEvent.click(
    screen.getByRole("button", { name: "Delete Research department" }),
  );
  await screen.findByRole("heading", { name: "Delete department" });
  expect(deleteOrganizationRecord).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: text.records.delete }));
  await screen.findByText(text.records.deleted);
  expect(deleteOrganizationRecord).toHaveBeenCalledWith("department", "dept");
});

test("new company form sends the fields defined by the company schema", async () => {
  rs.mocked(loadOrganizationDirectory).mockResolvedValue({
    items: [],
    next_offset: null,
  });
  rs.mocked(loadOrganizationFields).mockResolvedValue([
    {
      name: "spg_org_num",
      label: "Company code",
      source_type: "VARCHAR2",
      length: 255,
      group: "basic",
      required: true,
      identity: true,
    },
    {
      name: "descr",
      label: "Company name",
      source_type: "VARCHAR2",
      length: 255,
      group: "basic",
      required: true,
      identity: false,
    },
    {
      name: "eff_status",
      label: "Status",
      source_type: "VARCHAR2",
      length: 255,
      group: "basic",
      required: true,
      identity: false,
    },
  ]);
  rs.mocked(saveOrganizationRecord).mockResolvedValue({
    id: "company",
    fields: {},
  });
  mount(<OrganizationDirectory kind="company" />);
  fireEvent.click(screen.getByRole("button", { name: text.records.add }));
  const code = await screen.findByLabelText("Company code (spg_org_num)");
  expect(code.hasAttribute("readonly")).toBe(false);
  fireEvent.change(code, { target: { value: "00321" } });
  fireEvent.change(screen.getByLabelText("Company name (descr)"), {
    target: { value: "Example company" },
  });
  fireEvent.click(screen.getByRole("button", { name: enUS.common.save }));
  await screen.findByText(text.records.saved);
  expect(saveOrganizationRecord).toHaveBeenCalledWith(
    "company",
    { spg_org_num: "00321", descr: "Example company", eff_status: "A" },
    undefined,
  );
});
