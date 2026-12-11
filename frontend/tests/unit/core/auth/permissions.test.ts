import { describe, expect, it } from "@rstest/core";

import { hasPermission, PERMISSIONS } from "@/core/auth/permissions";
import { userSchema } from "@/core/auth/types";

describe("hasPermission", () => {
  it("grants a permission present in the resolved list", () => {
    expect(
      hasPermission(
        { permissions: ["threads:read", "threads:delete"] },
        PERMISSIONS.THREADS_DELETE,
      ),
    ).toBe(true);
  });

  it("denies a permission absent from the resolved list", () => {
    expect(
      hasPermission(
        { permissions: ["threads:read"] },
        PERMISSIONS.THREADS_DELETE,
      ),
    ).toBe(false);
  });

  it("treats an absent permissions field as permissive (pre-Phase-4 backend)", () => {
    // 混合式的旧后端/新前端部署决不能隐藏
    // 呼叫者仍然能执行的行动——网关路线卫士
    // 停留在执法点， UI 战地只是咨询。
    expect(hasPermission({}, PERMISSIONS.RUNS_CANCEL)).toBe(true);
  });

  it("treats a null permissions field as permissive", () => {
    // 信誉创建反应(登记/初始化)序列化 null;
    // 他们从来不广告空置的赠款套。
    expect(hasPermission({ permissions: null }, PERMISSIONS.RUNS_CANCEL)).toBe(
      true,
    );
  });

  it("treats a not-yet-loaded user as permissive", () => {
    expect(hasPermission(null, PERMISSIONS.THREADS_DELETE)).toBe(true);
    expect(hasPermission(undefined, PERMISSIONS.THREADS_DELETE)).toBe(true);
  });

  it("maps the runs:create composer gate onto the /me permission list", () => {
    expect(PERMISSIONS.RUNS_CREATE).toBe("runs:create");
    expect(
      hasPermission({ permissions: ["runs:create"] }, PERMISSIONS.RUNS_CREATE),
    ).toBe(true);
    expect(
      hasPermission({ permissions: ["runs:read"] }, PERMISSIONS.RUNS_CREATE),
    ).toBe(false);
  });
});

describe("userSchema permissions field", () => {
  const baseUser = {
    id: "user-1",
    email: "user@example.test",
    system_role: "user" as const,
  };

  it("parses a /me payload that carries effective permissions", () => {
    const parsed = userSchema.parse({
      ...baseUser,
      permissions: ["threads:read", "runs:cancel"],
    });
    expect(parsed.permissions).toEqual(["threads:read", "runs:cancel"]);
  });

  it("parses a /me payload from a pre-Phase-4 backend (field absent)", () => {
    const parsed = userSchema.parse(baseUser);
    expect(parsed.permissions).toBeUndefined();
  });

  it("parses a credential-creation payload that carries null", () => {
    const parsed = userSchema.parse({ ...baseUser, permissions: null });
    expect(parsed.permissions).toBeNull();
  });
});
