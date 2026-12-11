import { expect, test, type APIRequestContext } from "@playwright/test";
import { z } from "zod";

const APP =
  process.env.E2E_APP_URL ??
  `http://localhost:${process.env.E2E_FRONTEND_PORT ?? "3000"}`;

// 复制和断言是英语的。将浏览器的定位接上，所以
// 前端的i18n分辨率不能与 CI 机器相漂移。
test.use({ locale: "en-US" });

// 网关响应会形成这个分量取决于(在边界上被分出一次).
const CreatedProject = z.object({ id: z.string() });
const UploadedDocument = z.object({ document: z.object({ id: z.string() }) });
const TrashListing = z.object({
  documents: z.array(z.object({ id: z.string() })),
});

/**
 * 第2层(前置合同):"Empty
 * dash"必须准确删除其确认列表。
 *
 * 刚刚被倒置的文档在保留窗口内坐落了很长一段时间，
 * 所以除了动作本身之外，没有什么可以删除它——保
 * 留扫描只恢复已过期行。 设置通过 UI 使用的同
 * 源代理网关，真实 SQLite,真实文件系统。
 * 测试下的行动是按下按钮，以及它对网关状态的影响。
 */
async function seedTrashedDocument(
  request: APIRequestContext,
  name: string,
): Promise<string> {
  const created = await request.post(`${APP}/api/projects`, {
    data: { name: `e2e-trash-${name}` },
  });
  expect(created.status(), await created.text()).toBe(201);
  const projectId = CreatedProject.parse(await created.json()).id;

  const uploaded = await request.post(
    `${APP}/api/projects/${projectId}/documents`,
    {
      multipart: {
        file: {
          name,
          mimeType: "text/plain",
          buffer: Buffer.from("freshly trashed bytes"),
        },
      },
    },
  );
  expect(uploaded.status(), await uploaded.text()).toBe(201);
  const documentId = UploadedDocument.parse(await uploaded.json()).document.id;

  const trashed = await request.delete(
    `${APP}/api/projects/${projectId}/documents/${documentId}`,
  );
  expect(trashed.status(), await trashed.text()).toBe(204);
  return documentId;
}

async function listedTrashIds(request: APIRequestContext): Promise<string[]> {
  const listing = await request.get(`${APP}/api/trash/documents`);
  expect(listing.status(), await listing.text()).toBe(200);
  return TrashListing.parse(await listing.json()).documents.map(
    (document) => document.id,
  );
}

test.describe("trash empty action (real backend)", () => {
  test("Empty trash permanently deletes a freshly trashed document", async ({
    page,
    context,
  }) => {
    const name = `e2e-trash-${Date.now()}.txt`;
    const documentId = await seedTrashedDocument(context.request, name);

    await page.goto("/workspace/trash", { waitUntil: "domcontentloaded" });
    await expect(page.getByText(name, { exact: true })).toBeVisible();

    await page.getByTestId("trash-empty-button").click();
    // 倒数不可知:测试拥有一行，但垃圾视图(
    // 因此确认)覆盖了账户中的每一行被倒数。
    await expect(
      page.getByText(
        /documents? will be permanently deleted\. This cannot be undone\./,
      ),
    ).toBeVisible();
    await page
      .getByRole("dialog")
      .getByRole("button", { name: "Empty trash", exact: true })
      .click();

    // 该行离开视图和网关的垃圾永远:
    // 确认承诺永久删除，而不是保留等。
    await expect(page.getByText(name, { exact: true })).toHaveCount(0);
    await expect
      .poll(
        async () =>
          (await listedTrashIds(context.request)).includes(documentId),
        {
          message: "the purged row must be gone from GET /api/trash/documents",
        },
      )
      .toBe(false);
  });
});
