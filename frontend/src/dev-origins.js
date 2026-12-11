/**
 * 允许从非原产地 `pnpm dev` 装载 Next.js
 * dev-server资源 `/_next/*`,
 * `/__nextjs_font/*`, HMR 的宿主开始。
 *
 * Next.js 除非列出主机， 否则用403来回答这些请求， 因此打
 * 开了一个 Dev 堆栈。 LAN 地址或代理主机名服务于 SSR
 * HTML 却从来不会水合物:页面会让它变得如此，而且上面没有任何反应。
 *
 * 仅以 Dev- only——下个忽略了 `allowedDevOrigins` 生产建设。
 */

/**
 * 将一个条目减少为赤主机 `allowedDevOrigins` 相匹配。
 *
 * 下一个匹配只存在于主机上， 因此一个仍然带有一个方案、 端
 * 口或路径匹配的条目将完全匹配， 并且让呼叫者拥有他们想要修复
 * 的相同的403。 接受 URL 地址栏上的人自然复制出来。
 *
 * @param {string} value
 * @returns {字符串} 裸主机， 或 `""` 如果条目为空
 */
function normalizeHost(value) {
  let host = value.trim();
  if (!host) return "";

  host = host.replace(/^[a-z][a-z0-9+.-]*:\/\//i, "");
  host = host.replace(/[/?#].*$/, "");

  const bracketedIpv6 = /^\[([^\]]+)\](?::\d+)?$/.exec(host);
  if (bracketedIpv6) return bracketedIpv6[1];

  // 赤色的IPv6字有数个分号，没有可剥去的端口。只有
  // 一分号可以是一个 `host:port` 分隔符。
  if ((host.match(/:/g) ?? []).length === 1) {
    host = host.replace(/:\d+$/, "");
  }
  return host;
}

/**
 * 将逗号分隔的主机列表分解为形状 `allowedDevOrigins` 所期望的。
 *
 * @param {string | undefined} raw
 * @returns {弦} (弦声)
 */
export function parseAllowedDevOrigins(raw) {
  return (raw ?? "").split(",").map(normalizeHost).filter(Boolean);
}

/**
 * 从环境读取配置的主机。
 *
 * @param {Record<string, string | undefined>} [env]
 * @returns {弦} (弦声)
 */
export function getAllowedDevOrigins(env = process.env) {
  return parseAllowedDevOrigins(env.DEER_FLOW_DEV_ALLOWED_ORIGINS);
}
