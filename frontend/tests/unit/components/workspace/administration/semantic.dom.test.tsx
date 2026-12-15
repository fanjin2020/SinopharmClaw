import { afterEach, expect, test, rs } from "@rstest/core";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import { KnowledgeEditor } from "@/components/workspace/administration/applications/knowledge-editor";
import { enUS } from "@/core/i18n/locales/en-US";
import type {
  Application,
  Knowledge,
  Source,
} from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

rs.mock("@/core/i18n/hooks", () => ({ useI18n: () => ({ t: enUS }) }));
rs.mock("@/core/organization/directory", () => ({ directoryApi: rs.fn() }));
afterEach(() => {
  cleanup();
  rs.clearAllMocks();
});

function setup() {
  const field = {
    label: "金额",
    aliases: "",
    type: "INT",
    unique: false,
    numeric: true,
    enabled: true,
  };
  const initial: Knowledge = {
    revision: 4,
    scanned_at: "2026-01-01",
    tables: {
      orders: {
        label: "订单",
        enabled: true,
        mode: "code",
        company_key: "cid",
        fields: { amt: field },
      },
    },
    relations: [],
    metrics: [],
    insights: {
      tables: {
        orders: {
          label: "订单",
          fields: {
            amt: {
              label: "订单金额",
              evidence: "名称分词",
              category: "度量",
              sensitive: false,
            },
          },
        },
      },
      relations: [],
    },
  };
  render(
    <KnowledgeEditor
      app={{ id: "a" } as Application}
      source={{ id: "s", name: "运营库", published: true } as Source}
      initial={initial}
      refresh={async () => undefined}
      close={rs.fn()}
    />,
  );
}

test("学习建议只能手动采纳，保存草稿不发布", async () => {
  rs.mocked(directoryApi).mockResolvedValue({ revision: 5 });
  setup();
  fireEvent.click(screen.getByRole("button", { name: "智能学习" }));
  fireEvent.click(screen.getByRole("button", { name: "采纳 amt" }));
  expect(directoryApi).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "保存草稿" }));
  await waitFor(() =>
    expect(directoryApi).toHaveBeenCalledWith(
      "applications/a/sources/s/draft",
      "PUT",
      expect.objectContaining({
        revision: 4,
        tables: expect.objectContaining({
          orders: expect.objectContaining({
            fields: expect.objectContaining({
              amt: expect.objectContaining({
                label: "订单金额",
                enabled: true,
              }),
            }),
          }),
        }),
      }),
    ),
  );
});

test("路径图与虚拟值试算不会调用在线试问", async () => {
  rs.mocked(directoryApi).mockResolvedValue({
    checks: [
      {
        name: "订单总额",
        depends: [],
        path: ["orders", "cid"],
        value: "60",
        status: "变更",
      },
    ],
    removed: [],
  });
  setup();
  fireEvent.click(screen.getByRole("button", { name: /表关联关系/ }));
  expect(screen.getByText(/orders\.cid/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "试算与版本" }));
  fireEvent.click(screen.getByRole("button", { name: "校验并试算草稿" }));
  expect(await screen.findByText("60")).toBeTruthy();
  expect(directoryApi).toHaveBeenCalledWith(
    "applications/a/sources/s/inspect",
    "POST",
    expect.objectContaining({ revision: 4, samples: {} }),
  );
  expect(directoryApi).toHaveBeenCalledTimes(1);
});

test("通过指标中心新建指标并提交审核", async () => {
  rs.mocked(directoryApi).mockResolvedValue({ revision: 5 });
  setup();
  fireEvent.click(screen.getByRole("button", { name: /指标中心/ }));
  fireEvent.change(screen.getByLabelText("指标名称"), {
    target: { value: "订单总额" },
  });
  fireEvent.click(screen.getByRole("button", { name: "加入草稿" }));
  expect(directoryApi).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "确认并发布" }));
  await waitFor(() =>
    expect(directoryApi).toHaveBeenCalledWith(
      "applications/a/sources/s/knowledge",
      "PUT",
      expect.objectContaining({
        metrics: [
          expect.objectContaining({
            name: "订单总额",
            table: "orders",
            field: "amt",
          }),
        ],
      }),
    ),
  );
});
