export const FIXED_SCOPE_REVOKED =
  "固定公司范围授权已变更，订阅已暂停，请重新确认范围。";

const UNKNOWN_SCOPE = {
  description: "无法识别订阅的公司范围。",
  copyBlock: "无法复制此订阅，请在业务技能工坊重新确认公司范围。",
};

/** 固定范围只读脱敏后的数量。只有不带范围字段的旧绑定才沿用动态授权。 */
export function describeReportScope(binding: unknown) {
  if (binding == null) return null;
  if (typeof binding !== "object" || Array.isArray(binding))
    return UNKNOWN_SCOPE;
  if ("scope_mode" in binding && binding.scope_mode === "fixed") {
    const count = "company_count" in binding ? binding.company_count : null;
    const companies =
      typeof count === "number" && Number.isSafeInteger(count) && count > 0
        ? `固定 ${count} 家公司`
        : "固定公司范围";
    return {
      description: `${companies}。新增授权的公司不会自动加入，已选公司被撤权时订阅会暂停。`,
      copyBlock: "固定公司订阅无法复制，请在业务技能工坊重新选择公司并订阅。",
    };
  }
  if ("company_count" in binding || "companies" in binding)
    return UNKNOWN_SCOPE;
  if ("scope_mode" in binding && binding.scope_mode !== "dynamic")
    return UNKNOWN_SCOPE;
  const mode =
    "scope_mode" in binding ? "动态全部授权" : "旧订阅仍按动态全部授权执行";
  return {
    description: `${mode}。每次按当时的授权范围执行，新增授权的公司会自动加入。`,
    copyBlock: null,
  };
}

/** 复制会创建新订阅，不能把固定公司的脱敏摘要或未确认的旧绑定直接提交。 */
export function duplicateReportSubscription(
  binding: unknown,
  confirmed?: boolean,
) {
  const scope = describeReportScope(binding);
  if (scope?.copyBlock) throw new Error(scope.copyBlock);
  if (!confirmed || !binding || typeof binding !== "object")
    throw new Error("请确认副本使用动态全部授权。");
  return { ...binding, scope_mode: "dynamic" };
}
