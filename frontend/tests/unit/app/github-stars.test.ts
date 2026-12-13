import { afterEach, describe, expect, it, rs } from "@rstest/core";

import { GET } from "@/app/github-stars/route";

afterEach(() => {
  rs.restoreAllMocks();
});

describe("旧版首页计数接口", () => {
  it("已停用且不会向外部服务发请求", () => {
    const fetch = rs.spyOn(globalThis, "fetch");
    const response = GET();
    expect(response.status).toBe(410);
    expect(response.body).toBeNull();
    expect(fetch).not.toHaveBeenCalled();
  });
});
