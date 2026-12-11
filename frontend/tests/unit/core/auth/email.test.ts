import { describe, expect, test } from "@rstest/core";

import { isValidEmail } from "@/core/auth/email";

// 后端身份计划有意接受更严格的地址验证器拒绝 `emailSchema`,
// 在@ /core/auth/types 中是空的
// `z.string().min(1)`。 用于将决定交给浏览
// 器的 `type="email"` 约束的认证表，它拒绝提交
// 处理器运行前的任何非 ASCII 本地部分 — — 类似账户
// `用户@example.com` (通过 API,一个管
// 理员，或 OIDC ) 无法通过密码表#7488 签名).
describe("auth email validation", () => {
  test("accepts addresses the backend accepts, including non-ASCII local parts", () => {
    expect(isValidEmail("用户@example.com")).toBe(true);
    expect(isValidEmail("wíérd@name.example")).toBe(true);
    expect(isValidEmail("someone@example.com")).toBe(true);
    expect(isValidEmail("a@b")).toBe(true);
  });

  test("accepts surrounding whitespace (trimmed before the check)", () => {
    expect(isValidEmail("  user@example.com  ")).toBe(true);
  });

  test("rejects values without a usable local@domain shape", () => {
    expect(isValidEmail("not-an-email")).toBe(false);
    expect(isValidEmail("@example.com")).toBe(false);
    expect(isValidEmail("user@")).toBe(false);
    expect(isValidEmail("a@b@c.example")).toBe(false);
    expect(isValidEmail("a b@example.com")).toBe(false);
  });

  test("rejects empty and blank input", () => {
    expect(isValidEmail("")).toBe(false);
    expect(isValidEmail("   ")).toBe(false);
  });
});
