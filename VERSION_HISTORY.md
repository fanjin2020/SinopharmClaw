# SinopharmClaw 版本记录

记录 SinopharmClaw 的部署、功能和文档更新。日期按北京时间（UTC+8）记录。项目基于 [DeerFlow v2.2.0](https://github.com/bytedance/deer-flow/tree/v2.2.0)。

## 2026-12-11

### 新增

- 在 H3 部署工作台前端和网关，接入 Ollama 的 `qwen2:7b` 模型，使用 SQLite 保存应用账号和会话。
- 创建 GitHub 私有仓库 `fanjin2020/SinopharmClaw`，将 `sinopharm` 设为默认分支。 [仓库首个自有提交 68d762f](https://github.com/fanjin2020/SinopharmClaw/commit/68d762fdabcf150f2045a639ffa728fee122e74a)
- 新增独立的版本记录，按日期登记已完成的变更。

### 修改

- 在 H3 启用本地账号注册和自定义智能体管理。普通用户可从登录页注册，登录后可进入智能体管理。
- 将侧栏「设置和更多」改为「设置」，点击直接打开设置面板。移除原下拉菜单中的官网、GitHub、报告问题、联系我们和关于入口。 [设置菜单提交 68d762f](https://github.com/fanjin2020/SinopharmClaw/commit/68d762fdabcf150f2045a639ffa728fee122e74a)
- 中文化 2,467 个文件中的说明性注释，重写 40 份中文 README，移除 7 份旧的多语言副本。 [中文化提交 e890fef](https://github.com/fanjin2020/SinopharmClaw/commit/e890fef181a892279420206ab06915f8bec8e7b9)
- 将 GitHub 仓库首页的简介改为中文。 [仓库首页](https://github.com/fanjin2020/SinopharmClaw)
