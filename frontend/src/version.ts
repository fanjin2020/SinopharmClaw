/**
 * 显示于 UI (关于页面等) 优先构建时间 NEXT_PUBLIC_APP_VERSION,
 * 哪个夜晚 CI 设置为
 * `<base>-nightly.<YYYYMMDD>-<short_sha>` (比对 Helm
 * 图表的夜行图)。 package.json本地 dev 和标签驱动
 * 的版本创建， 以 package.json 已校验以匹配 git 标记
 * (参见脚本/ verify_versions.sh +.github/workflows/ verify-versions.yml.
 */
import pkg from "../package.json";

// `||` (不是 `??` )是故意的:前端多克文件集
// NEXT_PUBLIC_APP_VERSION =")用于放行/局部建筑，而空弦必须倒入
// pkg.version,就像一个未定的var. `??` 会保留"".
// eslint-disable-next-line @typescript-eslint/prefer-nullish-coalescing
export const APP_VERSION = process.env.NEXT_PUBLIC_APP_VERSION || pkg.version;
