import { type Locator, type Page, expect, test } from "@playwright/test";

import { mockLangGraphAPI } from "./utils/mock-api";

const ARTIFACT_PATH = "/artifact-fixtures/report.html";
const THREAD_ID = "00000000-0000-0000-0000-000000003125";

function writeFileMessages() {
  return [
    {
      type: "human",
      id: "msg-human-artifact",
      content: [{ type: "text", text: "Create a report artifact" }],
    },
    {
      type: "ai",
      id: "msg-ai-write-artifact",
      content: "",
      tool_calls: [
        {
          id: "write-file-artifact",
          name: "write_file",
          args: {
            description: "Writing report artifact",
            path: ARTIFACT_PATH,
            content:
              "<!doctype html><html><body><h1>Report draft</h1></body></html>",
          },
        },
      ],
    },
    {
      type: "tool",
      id: "msg-tool-write-artifact",
      name: "write_file",
      tool_call_id: "write-file-artifact",
      content: "OK",
    },
  ];
}

async function panelWidth(panel: Locator): Promise<number> {
  const box = await panel.boundingBox();
  return box?.width ?? 0;
}

async function dragPanel(handle: Locator, ...deltas: number[]): Promise<void> {
  // 悬浮()等待一个稳定的边框: 开口动画会移动 1px
  // 宽分取器， 因此坐标读取任何早期的完全错过它。
  await handle.hover();
  await expect(handle).toHaveAttribute("data-separator", "hover");

  const box = await handle.boundingBox();
  expect(box).not.toBeNull();
  const y = box!.y + box!.height / 2;
  const x = box!.x + box!.width / 2;

  const mouse = handle.page().mouse;
  await mouse.down();
  await expect(handle).toHaveAttribute("data-separator", "active");
  let currentX = x;
  for (const delta of deltas) {
    currentX += delta;
    await mouse.move(currentX, y, { steps: 10 });
  }
  await mouse.up();
}

/** 将左侧的分隔符拖动 `distance` px, 将右面板拓宽。 */
async function widenPanel(handle: Locator, distance: number): Promise<void> {
  await dragPanel(handle, -distance);
}

/** 将分隔符右移到 `distance` px, 缩小右边的面板。 */
async function narrowPanel(handle: Locator, distance: number): Promise<void> {
  await dragPanel(handle, distance);
}

async function openArtifact(page: Page): Promise<void> {
  await expect(page.getByText(ARTIFACT_PATH)).toBeVisible({ timeout: 15_000 });
  await page.getByText(ARTIFACT_PATH).click();
}

test.describe("Artifacts panel resize", () => {
  test.beforeEach(async ({ page }) => {
    mockLangGraphAPI(page, {
      threads: [
        {
          thread_id: THREAD_ID,
          title: "Artifact panel resize",
          messages: writeFileMessages(),
        },
      ],
    });
    await page.goto(`/workspace/chats/${THREAD_ID}`);
  });

  test("the divider resizes the artifacts panel", async ({ page }) => {
    await openArtifact(page);

    const artifactsPanel = page.locator("#artifacts");
    await expect(artifactsPanel).toBeVisible();

    const handle = page.locator('[data-slot="resizable-handle"]');
    await expect(handle).toBeVisible();
    await handle.hover();

    const widthBefore = await panelWidth(artifactsPanel);
    expect(widthBefore).toBeGreaterThan(0);

    await widenPanel(handle, 200);

    await expect
      .poll(async () => panelWidth(artifactsPanel))
      .toBeGreaterThan(widthBefore + 100);
  });

  test("drag-collapse closes the panel and it can be reopened", async ({
    page,
  }) => {
    await openArtifact(page);

    const artifactsPanel = page.locator("#artifacts");
    const group = page.locator('[data-slot="resizable-panel-group"]');
    const handle = page.locator('[data-slot="resizable-handle"]');
    await expect(artifactsPanel).toBeVisible();

    await narrowPanel(handle, 500);

    await expect(artifactsPanel).toBeHidden();
    await expect(handle).toHaveAttribute("data-separator", "disabled");

    await openArtifact(page);
    await expect(artifactsPanel).toBeVisible();

    const groupWidth = await panelWidth(group);
    await expect
      .poll(async () => panelWidth(artifactsPanel))
      .toBeGreaterThan(groupWidth * 0.19);
  });

  test("reversing a collapse drag before release keeps the panel open", async ({
    page,
  }) => {
    await openArtifact(page);

    const artifactsPanel = page.locator("#artifacts");
    const handle = page.locator('[data-slot="resizable-handle"]');
    await expect(artifactsPanel.getByText("report.html")).toBeVisible();

    // 跨越倒塌阈值， 然后在点出前反转相同
    // 的拖曳。 最后的非零布局应该保持开放。
    await dragPanel(handle, 500, -500);

    await expect(artifactsPanel).toHaveAttribute("aria-hidden", "false");
    await expect(artifactsPanel.getByText("report.html")).toBeVisible();
    await expect(handle).not.toHaveAttribute("data-separator", "disabled");
  });

  test("a dragged width is kept when the panel is reopened", async ({
    page,
  }) => {
    await openArtifact(page);

    const artifactsPanel = page.locator("#artifacts");
    await expect(artifactsPanel).toBeVisible();

    const handle = page.locator('[data-slot="resizable-handle"]');
    await handle.hover();
    const widthBefore = await panelWidth(artifactsPanel);
    await widenPanel(handle, 200);
    await expect
      .poll(async () => panelWidth(artifactsPanel))
      .toBeGreaterThan(widthBefore + 100);
    const widthAfterDrag = await panelWidth(artifactsPanel);

    await artifactsPanel
      .getByRole("button", { name: /close/i })
      .first()
      .click();
    await expect(artifactsPanel).toBeHidden();

    await openArtifact(page);
    await expect(artifactsPanel).toBeVisible();

    await expect
      .poll(async () => panelWidth(artifactsPanel))
      .toBeGreaterThan(widthAfterDrag - 20);
  });
  test("opening animates the width, dragging does not", async ({ page }) => {
    await expect(page.getByText(ARTIFACT_PATH)).toBeVisible({
      timeout: 15_000,
    });

    // 听取过渡而不是采样宽度: `transitionrun`
    // 过渡创建时会起火，所以装入
    // 的机器抛放帧不能将真实的动画变成被忽略的。
    await page.evaluate(() => {
      const store = window as unknown as { __transitions?: string[] };
      store.__transitions = [];
      document.addEventListener(
        "transitionrun",
        (event) => {
          store.__transitions?.push(event.propertyName);
        },
        true,
      );
    });

    await page.getByText(ARTIFACT_PATH).click();

    await expect
      .poll(async () =>
        page.evaluate(
          () =>
            (window as unknown as { __transitions: string[] }).__transitions,
        ),
      )
      .toContain("flex-grow");

    const artifactsPanel = page.locator("#artifacts");
    const handle = page.locator('[data-slot="resizable-handle"]');
    await expect(artifactsPanel).toBeVisible();
    await handle.hover();

    const transitionDuringDrag = await (async () => {
      const box = await handle.boundingBox();
      const mouse = page.mouse;
      await mouse.down();
      await mouse.move(box!.x - 120, box!.y + box!.height / 2, { steps: 5 });
      const transition = await page.evaluate(() => {
        // `[data-panel]` 是图书库大小的元素。
        // `className` 登陆上的儿童不是弹性项目。
        const panel = document
          .querySelector("#artifacts")
          ?.closest("[data-panel]");
        return panel
          ? window.getComputedStyle(panel).transitionProperty
          : "missing";
      });
      await mouse.up();
      return transition;
    })();

    expect(transitionDuringDrag).not.toContain("flex-grow");
  });
});
