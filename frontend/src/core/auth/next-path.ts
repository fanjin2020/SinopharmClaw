export const DEFAULT_AUTH_NEXT_PATH = "/workspace";

// 解析器 URL 在解析前删除了分页 LF 和 CR,因此 `/\n//evil.example`
// 通过下面的 `//` 检查，然后导航到 `//evil.example`.
// 拒绝每个 C0 和 DEL 控制，而不是只取消三个控制。
function hasControlCharacter(value: string): boolean {
  for (let index = 0; index < value.length; index++) {
    const code = value.charCodeAt(index);
    if (code < 0x20 || code === 0x7f) {
      return true;
    }
  }
  return false;
}

export function validateAuthNextPath(
  nextPath: string | null | undefined,
): string | null {
  if (!nextPath) {
    return null;
  }
  if (!nextPath.startsWith("/")) {
    return null;
  }
  if (nextPath.startsWith("//")) {
    return null;
  }
  if (nextPath.includes("\\") || nextPath.includes(":")) {
    return null;
  }
  if (hasControlCharacter(nextPath)) {
    return null;
  }
  return nextPath;
}

export function resolveAuthNextPath(
  nextPath: string | null | undefined,
  fallback = DEFAULT_AUTH_NEXT_PATH,
): string {
  return validateAuthNextPath(nextPath) ?? fallback;
}
