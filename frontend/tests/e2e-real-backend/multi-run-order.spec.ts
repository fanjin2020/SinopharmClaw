import { expect, test } from "@playwright/test";

/**
 * 第2层(跨地合同):复制上游期#
 * 3352——在检查点不再持有旧消息后(
 * 后上下文压缩),前端从每跑端点重建历
 * 史会话，重建顺序必须按时间顺序排列。
 *
 * 危险的班级，这个警卫:a BACKEND 更改为静静地按键运行 FRONTEND
 * 后端( 后端) `list_by_thread` 返回运行 NEWEST-FIRST
 * (PR #2932) 预#3354 前端斜线从尾端运行， PREPENDED
 * 每页已装入( E)`core/threads/hooks.ts`),
 * 这倒置顺序。一个仅后端命令的测试是绿色的，整个时间 #3352 现场直播，还有
 * 前端回归单元在 a 模拟中测试"后端返回最新第一"的
 * 硬码——因此只有真实后端对应的真实前端才能捕获去色克。
 *
 * 这驱动了 REAL 前端对一 REAL 网关，有两道种子
 * 跑道和 NO 检查点(锯木所逼出每道跑道重装为唯一真相
 * 来源),然后声称第一跑道的信息使 ABOVE 第二跑道。
 * 没有型号，没有录音，没有 API 密钥——跑道
 * 通过只挂在回放上网关的试验专用终点来进行播种。
 */
const APP =
  process.env.E2E_APP_URL ??
  `http://localhost:${process.env.E2E_FRONTEND_PORT ?? "3000"}`;

// 分化标记因此 getByText 不能与 UI 铬相撞。
const ALPHA = "ALPHA-FIRST-QUESTION-7f3a2c";
const OMEGA = "OMEGA-SECOND-QUESTION-9b21d4";

test.describe("multi-run thread renders chronologically (replay, no API key)", () => {
  test("first run renders above second run after history rebuild (#3352)", async ({
    page,
    context,
  }) => {
    const uniq = `${Date.now()}-${Math.floor(Math.random() * 1e6)}`;
    const threadId = `e2e-multi-run-${uniq}`;
    const email = `e2e-${uniq}@example.com`;

    // 通过前端来源( 相同的原产地代理) 注册， 因此将认证
    // cookie 存储为 localhost 并转交人权委员会网关通过
    // next.config 重写——从浏览器中永远不要交叉出源。
    const reg = await context.request.post(`${APP}/api/v1/auth/register`, {
      data: { email, password: "very-strong-password-123" },
    });
    expect(reg.status(), await reg.text()).toBe(201);

    const cookies = await context.cookies();
    const csrf = cookies.find((c) => c.name === "csrf_token")?.value;
    expect(csrf, "register must set csrf_token cookie").toBeTruthy();

    // 种子分一会话两跑:跑出一 ALPHA 更老，跑出二 OMEGA
    // 更新，所以真正的后端 list_by_thread 将他们
    // 最新一的还原。 No 检查点是种子——即#3352先决条件。
    const seed = await context.request.post(`${APP}/api/test-only/seed-runs`, {
      headers: { "X-CSRF-Token": csrf! },
      data: {
        thread_id: threadId,
        runs: [
          {
            run_id: `${threadId}-r1`,
            created_at: "2026-01-01T00:00:00+00:00",
            messages: [
              { role: "human", content: ALPHA, id: `${threadId}-a-h` },
              { role: "ai", content: "ALPHA reply", id: `${threadId}-a-a` },
            ],
          },
          {
            run_id: `${threadId}-r2`,
            created_at: "2026-01-01T00:01:00+00:00",
            messages: [
              { role: "human", content: OMEGA, id: `${threadId}-o-h` },
              { role: "ai", content: "OMEGA reply", id: `${threadId}-o-a` },
            ],
          },
        ],
      },
    });
    expect(seed.status(), await seed.text()).toBe(200);

    // 装入会话新鲜-触发 useThreadHistory 每跑重装路径。
    await page.goto(`/workspace/chats/${threadId}`);

    const alpha = page.getByText(ALPHA, { exact: false });
    const omega = page.getByText(OMEGA, { exact: false });
    await expect(alpha).toBeVisible({ timeout: 60_000 });
    await expect(omega).toBeVisible({ timeout: 30_000 });
    // 每个标记精确制作一次(防止意外重复匹配).
    expect(await alpha.count(), "ALPHA should render exactly once").toBe(1);
    expect(await omega.count(), "OMEGA should render exactly once").toBe(1);

    // 合同: ALPHA (第一跑步)必须完成 ABOVE OMEGA (第二
    // 次跑步),与 #3352 错误每个运行的重建倒置此和 OMEGA 使第一。
    const alphaBox = await alpha.first().boundingBox();
    const omegaBox = await omega.first().boundingBox();
    expect(alphaBox, "ALPHA must have a layout box").toBeTruthy();
    expect(omegaBox, "OMEGA must have a layout box").toBeTruthy();
    expect(
      alphaBox!.y,
      `chronological order broken: ALPHA(first run) rendered at y=${alphaBox!.y}, OMEGA(second run) at y=${omegaBox!.y} — backend list_by_thread ordering and frontend history rebuild are out of sync (#3352)`,
    ).toBeLessThan(omegaBox!.y);
  });
});
