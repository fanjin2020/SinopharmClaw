export type Impact = {
  stamp: string;
  roles: number;
  grants: number;
  assets: number;
  bindings: number;
  joint: number;
  names: string[];
  withdrawn?: number;
  changes?: Record<string, { count: number; names: string[] }>;
};

// 展示可能受影响的引用，不把清单当作授权。提交时网关会重新核验。
export function describeImpact(info: Impact) {
  return [
    "当前来源关联 " +
      info.roles +
      " 个角色、" +
      info.grants +
      " 项字段授权、" +
      info.joint +
      " 个联合指标、" +
      info.assets +
      " 个资产版本、" +
      info.bindings +
      " 项有效绑定。",
    ...Object.entries(info.changes ?? {}).map(
      ([label, item]) =>
        label +
        " " +
        item.count +
        " 项　" +
        item.names.join("、") +
        (item.count > 10 ? " 等" : ""),
    ),
    info.withdrawn === undefined
      ? ""
      : "预计收回 " + info.withdrawn + " 项字段授权。",
    info.names.length
      ? "请核对技能（最多列出 8 个） " + info.names.join("、")
      : "",
  ]
    .filter(Boolean)
    .join("\n");
}
