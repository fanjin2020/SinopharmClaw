/**
 * 允许使用 authn 密码表使用的电子邮件语法检查。
 * 包围的白空间被接受。呼叫者必须提交修剪后的地址。
 *
 * 后端身份计划有意接受更严格的验证者拒绝的地址——见 `emailSchema`
 * `@/core/auth/types`,这是一空
 * `z.string().min(1)`,因为 API - 创建的账户，
 * 管理员和 OIDC 身份可能携带非 ASCII 本地部分等地址。
 *
 * 然而浏览器的 `type="email"` 约束验证，在表格
 * 的提交处理器运行之前拒绝任何非 ASCII 本地部分，因此，一
 * 个像 `用户@example.com` 这样的账户即使 API
 * 的认证机构为它发会#7488,还是永远无法通过密码表签名。
 *
 * 认证表因此禁用本地约束验证 `noValidate`,
 * 代之以应用此检查 JS。 它必须严格保持弱
 * 于后端接受的内容: 完全是一个“ @”, 一个非
 * 空的本地部分和域， 没有空白的空间。 超出此范围的
 * 任何部分都留给后端， 也就是地址可以账户的权威。
 */
export function isValidEmail(value: string): boolean {
  const address = value.trim();
  const at = address.indexOf("@");
  if (at <= 0 || at !== address.lastIndexOf("@")) {
    return false;
  }
  const domain = address.slice(at + 1);
  if (!domain) {
    return false;
  }
  return !/\s/.test(address);
}
