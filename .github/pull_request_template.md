<!-- 引用一个相关的问题与 #123。 使用 Fixes / Closers
     / 解决合并时自动关闭它。 如果 PR 不提及问题， 删去此行。 -->
Fixes #

## Why

<!-- 为什么要打开这个 PR?
       - 触发器——是什么让你写这个的?你撞到的缺陷，
         你需要的特征，技术债务，还是一个活字问题?
       - 正在处理的痛苦——用户的遭遇问题，或者是什么解开障碍。
     对于非三角特性，请先打开一个问题/讨
     论，在写出代码之前，先对范围进行对齐。 -->


## What changed

<!-- 从用户/呼叫者的角度描述变化，而不是作为代码diff. e.g:
       - 和解现在有一个"海关端点"字段，默认关闭"
       - "后起 /api/chat 增一 `stream` 旗，默认为 false ".
       - "默认模式由X改为Y——现有用户在首跑时通知". -->


## Surface area

<!-- 检查每个应用的框。审查者使用这个来进行审查范围。 -->

- [ ] **Frontend UI** — page / component / setting / interaction under `frontend/`
- [ ] **Backend API** — endpoint / SSE event / request-response shape under `backend/app`
- [ ] **Agents / LangGraph** — agent node, graph wiring, `langgraph.json`, or prompt change
  - Prompt-layer self-check: for every data source in the new text, what is its trust level, and which channel should it ride? Model-supplied or user-influenceable values belong on the untrusted, sanitized data channel (e.g. the task `HumanMessage`) — never interpolated into framework-owned system text, even neutralized.
- [ ] **Sandbox** — `docker/` or sandboxed execution
- [ ] **Skills** — change under `skills/`
- [ ] **Dependencies** — new/upgraded entry in `backend/pyproject.toml` or `frontend/package.json` (say what it buys us)
- [ ] **Default behavior change** — changes existing behavior without the user opting in (default model, default setting, data shape)
- [ ] **Docs / tests / CI only** — no runtime behavior change


## Screenshots / Recording

<!-- 如果您检查了"Frontend UI ",请附上显示入
     口的截图——用户发现变化的地方——而不仅仅是孤立的特性。
     行为改变最好在前后进行。 短的 GIF 欢迎。 -->


## Bug fix verification

<!-- 如果此 PR 不是错误修复， 请跳过( 删除) 此区域。

     虫子应该编码为失败测试，在修复前会红去。
     Confirm:
       - 复制错误的测试路径 :
       - 红了 `main`,绿了这枝? (是/否)
       - 如果红色测试不便宜写， 解释为什么和你做了什么代替。 -->


## Validation

<!-- 你跑的路程，至少是检查你改变过的地方
       后端执行 make lint 和 make test。前端执行 pnpm format、
       pnpm lint、pnpm typecheck、pnpm build 和
       make test。修改 frontend/ 后额外运行 make test-e2e。 -->


## AI assistance

<!-- Sinopharm 是一个 AI 项目——这里的大多数PR
     使用 AI 编码工具，这是受欢迎的。 解开它只会帮助审查人
     员校正读取diff的多近。请填入全部三个。不要删除该节。 -->

**Tool(s) used:** <!-- e.g. Claude 密码，光标， GitHub 副驾驶，代码，风起云起，或"无" -->

**How you used it:** <!-- e.g. "从一个谱中生成模块","自动完成","
     AI 写了测试，我写了"杂音". 即时或对话链接也很好。 -->

- [ ] I've read and understand every line of this change and take responsibility for it — it's not unreviewed AI output.

