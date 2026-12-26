// 定向测试专用。浏览器只与本次用例的回环服务通信，不使用真实员工账号。
import { chromium } from "@playwright/test";
import { createInterface } from "node:readline";

const host = process.env.SC_REVIEW_HOST;
const key = process.env.SC_INSTANCE_KEY;
if (!/^127\.0\.0\.1:\d+$/.test(host ?? "") || !key)
  throw Error("缺少本次测试实例");
const origin = "http://" + host;
const browser = await chromium.launch({
  headless: true,
  executablePath: process.env.SC_REVIEW_CHROME,
});
try {
  const page = await browser.newPage({
    extraHTTPHeaders: { "x-test-instance": key },
  });
  await page.route("**/*", (route) =>
    new URL(route.request().url()).origin === origin
      ? route.continue()
      : route.abort(),
  );
  await page.goto(origin);
  for await (const line of createInterface({ input: process.stdin })) {
    const input = JSON.parse(line);
    const result = await page.evaluate(
      async ({ path, method, headers, body }) => {
        if (new URL(path, location.origin).origin !== location.origin)
          throw Error("仅允许本机测试网关");
        const response = await fetch(path, {
          method,
          headers: { "Content-Type": "application/json", ...headers },
          body: body == null ? undefined : JSON.stringify(body),
        });
        return {
          status: response.status,
          headers: Object.fromEntries(response.headers.entries()),
          body: await response.text(),
        };
      },
      input,
    );
    process.stdout.write(JSON.stringify(result) + "\n");
  }
} finally {
  await browser.close();
}
