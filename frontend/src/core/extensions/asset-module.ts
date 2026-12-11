/** 原生模块图保存了相对的URL并认证了块导入。 */
export function importAssetModule(url: string): Promise<{ default: unknown }> {
  const absoluteURL = new URL(url, document.baseURI).href;
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.type = "module";
    script.crossOrigin = "use-credentials";
    script.src = absoluteURL;
    const cleanup = () => {
      clearTimeout(timer);
      script.onload = script.onerror = null;
      script.remove();
    };
    const fail = (error: unknown) => {
      cleanup();
      reject(
        error instanceof Error
          ? error
          : new Error("Plugin module failed", { cause: error }),
      );
    };
    // 停止主机等待加载/评价(包括顶级等待).
    // 删除节点不能取消原生评价或其后期副作用。
    const timer = setTimeout(
      () => fail(new Error("Plugin module timed out")),
      30_000,
    );
    script.onload = () => {
      // 证书脚本包含文档的模块映射。 重用该模块
      // 实例来获取其导出。 不把它取为 Blob。
      void import(
        /* webpackIgnore: true */ /* turbopackIgnore: true */ absoluteURL
      ).then((module: { default: unknown }) => {
        cleanup();
        resolve(module);
      }, fail);
    };
    script.onerror = () => fail(new Error("Plugin module unavailable"));
    document.head.append(script);
  });
}
