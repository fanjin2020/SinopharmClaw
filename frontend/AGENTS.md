# AGENTS.md

**业务技能工坊**　业务技能工坊使用 `src/components/workspace/skill-studio`，页面 `/workspace/capabilities/studio` 与个人技能分开。真实试跑不提交身份参数，切换应用或编辑后清空结果。对应交互测试为 `skill-studio.dom.test.tsx`。

- `skill-finder.tsx` 只展示网关返回的可用目录。模板不能凭单位填入指标，访谈手选传编号和版本。需求、选择或修订变化后旧建议失效。建议来源及降级提示以服务端响应为准。
- `use-trial-execution.ts` 按请求和查询条件丢弃迟到的结果。预检未知不能标成已关账。分别展示本次预览与回归核验，不能把试跑值填成独立基准。
- `subscribe-dialog.tsx` 对照本次条件与下次计划，切换动态范围需明确确认。任务详情不展示固定公司清单。改动后回归 `skill-studio-authoring.dom.test.tsx`、`skill-studio-trial.dom.test.tsx`、`skill-subscription.dom.test.tsx` 和对应定时任务测试。

**智能体共享技能** 输入和展示统一读取 assigned_skills，空数组不可回退个人技能。共享技能仅可使用，能力中心按来源分组。
报告预览复用单条回答的 PDF 导出。网关鉴权，关闭或切换时释放地址。运行 answer-export-actions.dom.test.tsx。

## Project Overview

工作台用 LangGraph SDK 支持会话、流式响应、产物、技能和工具。

首页使用中文。更新 src/content/zh/index.mdx 和 application 时核对 public/handbook、Word 与双语路由。
组织导入保留 JSON 原文，详情重开时刷新。智能体设置提交前比较绑定，避免覆盖并发修改。升级 Nextra 时检查 children 及 pnpm-workspace.yaml 补丁。

**Stack**: Next.js 16, React 19, TypeScript 5.8, Tailwind CSS 4, pnpm 10.26.2. Requires Node.js 22+ and pnpm 10.26.2+.

Core dependencies: `@langchain/langgraph-sdk` ^1.5.3 for orchestration/streaming,
`@langchain/core` ^1.1.15, and `@tanstack/react-query` ^5.90.17 for server state.
Registry UI: Shadcn, MagicUI, React Bits, Vercel AI SDK (see Code Style).

`pnpm-workspace.yaml` 将 `@xmldom/xmldom` 的旧 0.9.x 版本统一到 0.9.12，并把 Nextra 4.6.1 及文档主题依赖的 Zod 固定在 4.6.7。应用的 `package.json` 声明为 `^4.6.6`。调整覆盖项时同步更新锁文件、验证文档构建和缺少 `children` 的输入校验。

## Commands

业务网关请求使用 `gatewayFetch` 与生成的 `GatewayApiPath`。传入原始路径参数，由契约统一编码。已有共享业务客户端的相对路径通过 `gatewayFetchRelative` 校验路由和方法。CI 用 `node scripts/check-gateway-calls.mjs` 检查绕过契约的调用。

LangGraph SDK 自带流式传输，浏览器画面走 WebSocket。模拟路由、静态演示数据、首页星标、本地上传文件和剪贴板资源使用各自的传输。登录和制品页内资源使用 `gatewayRawFetch` 以保留自身的未授权响应处理。Next.js 内存代理通过契约转发既有上游地址、请求头和正文。

在 frontend 目录用 `../scripts/pnpm.py` 调用 pnpm。

- `dev` 默认 Webpack，`build` 和 `start` 用于生产。排查打包问题可设 `SINOPHARM_DEV_BUNDLER=turbo`。
- 提交前执行 `check`（`lint` 与 `typecheck`），按需运行 `lint:fix`、`format` 或 `format:write`。
- `test` 运行 Rstest。单测目录 `tests/unit/` 对应 `src/`，用 `@/` 导入。端到端测试用 `test:e2e`（Playwright Chromium）。
- Windows 为避开 Hyper-V/winnat 端口占用默认绑定 127.0.0.1，局域网用 `pnpm dev -- --hostname 0.0.0.0`。

`rstest.config.ts`: **node** runs `*.test.*` pure logic; **happy-dom** runs
`*.dom.test.*` components/hooks via `@testing-library/react` render/renderHook.
DOM costs ~3x: keep the split. Effect ordering, unmount cleanup and store
re-renders need DOM tests with real React.

Content/state suites may mock decorative `FlipDisplay` with
`tests/unit/helpers/flip-display.tsx`, preserving children, classes and keyed
remounts. Happy DOM 21's animation cancellation rejects `finished`; keep rejection
reporting enabled. Real Motion behavior belongs in Playwright.

E2E tests live under `tests/e2e/` and use Playwright with Chromium. They mock all backend APIs via `page.route()` network interception and test real page interactions (navigation, chat input, streaming responses). Config: `playwright.config.ts`. The real-backend auth contract in `tests/e2e-real-backend/auth-disabled-contract.spec.ts` and `backend/tests/test_auth_me_permissions.py` pin the complete route-permission list; update both when adding registered permissions (including `projects:read/write/delete`).

CI runs four E2E shards; only shard 1 runs auth recovery. Suite reports stay separate.

The dedicated `run-history.ts` hook replaces the unpaged runs hook. Show counts
only after a successful history read, never during initial loading or errors.
Scheduled run history uses task/page query keys and the existing live offset API.
Fetch 51 rows to display 50 plus a next-page sentinel; never append pages. Only
page zero polls or refreshes on focus/reconnect. Task switches reset to page zero,
and consumed AbortSignals cancel obsolete reads. Live offsets are not snapshots;
explicit mutations or navigation may observe newly inserted runs.
Run status `unmet` identifies a finished occurrence whose scheduled goal was not satisfied; keep it distinct from execution failure.
`core/scheduled-tasks/goal-outcome.ts` maps goal verdicts and host reason codes for run history; show known codes as localized labels; unknown codes, raw run errors and the evaluator's reason stay behind the run row's Details. Check-failure codes are "unchecked", not a miss. `contracts/scheduled_goal_notes_contract.json` pins the host strings it and `run-error.ts` match.
Scheduled-task views read state through the pure `core/scheduled-tasks` helpers (`status.ts`, `actions.ts`, `format.ts`, `describeTaskSchedule`, `errors.ts`) so list, detail and chat card agree. "Is a run active?" is `status === "running"` or `active_run_status` (a recurring task stays `enabled` while it runs). Default views show no IDs, ISO times, cron strings or enum names; errors localize by `detail.code` (`contracts/scheduled_task_errors_contract.json`) with raw text only behind Details. `tests/e2e/utils/readable.ts` and `tests/unit/helpers/readable.ts` assert this.
The tasks page (`app/workspace/scheduled-tasks/page.tsx`) only composes `components/workspace/scheduled-tasks/*`: list with status tabs, detail (Runs / Stops when / goal / Does / notes / History), outcome notice, create/edit/duplicate dialog (PATCH sends only changed fields, `null` clears) and the renew dialog that a `limits_exhausted` Resume opens. `?task_id=` selects a task; `?thread_id=` scopes the list to one chat.
`notification_group_connection_id` adds one Feishu group without changing personal
notifications. The selector requires `features.scheduled_tasks.group_notifications`
(absent = false); otherwise a saved target is preserved but explicitly clearable.
While the capability query is pending, show loading without a clear control.
Reuse `useChannelConnections`: offer connected Feishu `group` bindings with matching
nonempty metadata chat/workspace IDs. Show workspace names; disable unnamed groups
and never display raw IDs. Loading/errors preserve selections. PATCH omits unchanged
groups, clears with `null`, and leaves schedules untouched; Duplicate copies the group.
`BindFeishuGroup` uses the connect API for a persistent, copyable `/connect` command
and explicitly refreshes the shared query. The general connection poll stops early
when a private binding already exists, so cannot wait for a new group.
In chat, a `schedule_task` result becomes an `assistant:scheduled-task` group (`core/scheduled-tasks/tool-result.ts`, last card per task per turn; not a turn boundary) rendered by `ScheduledTaskCard`, which polls the task only while on screen. A human message with `additional_kwargs.deerflow_scheduled_origin` stays a `human` group with `scheduledOrigin`: `ScheduledRunPrompt` renders the origin's user-language parts, never the launched text, and it is not editable.
Server-created threads: `core/threads/origin.ts` reads `metadata.deerflow_origin` (`contracts/thread_origin_contract.json`), then `channel_source`, then a legacy `scheduled_task_id`; provider names come from `threads.origin.providers`. `core/threads/activity.ts` polls `/api/thread-activity` (mount `useThreadActivity` once; unmounting resets its cursor; first poll only seeds; invalidate lists only on server-origin threads, truncation or a higher `read_version`) and `useMarkThreadRead` posts reads. `core/scheduled-tasks/events.ts` loads a chat's lifecycle events, not gated on its task list; `placeTaskEvents` puts each at the end of its `after_run_id` turn. The UI language is saved as the `locale` preference once per session and on each switch, only when the Gateway's preferences include `locale`.
Thread rows (sidebar, `/workspace/chats`) show `ThreadOriginIcon` and, if `unread === true` and not the open thread, `ThreadUnreadDot` with `threads.unreadLabel` as row label. `WorkspaceSidebar` mounts `useThreadActivity`. Chat pages call `useMarkOpenThreadRead` once metadata loads (marks read on load, on an unread flip, on tab visible, and via its callback from `onFinish`).
Chat pages pass `useThreadScheduledTaskEvents` data to `MessageList` (`scheduledTaskEvents`; the custom-agent page also passes its agent for the run link), which renders `ScheduledTaskEventLine` through `VirtualMessageList.renderAfterGroup` at the `placeTaskEvents` position, inside the group's measured row. Lines are history: never gated on the task list. Channel provider cards (Settings and the sidebar list) render `ChannelScheduledUpdates` from `proactive_notifications`, and nothing when the field is absent.
Keep IM notification preferences viewer-fenced and separate from browser alerts; only confirmed server writes change switches.

## Architecture

Model controls: `core/models/use-model-control` + HumanInputCard.

Knowledge evidence is parsed in `core/citations/sources.ts` from version-1
ToolMessage artifacts. Message rows receive sources from preceding loaded tool
messages. `#knowledge-source-ID` links resolve to `KnowledgeCitation` and an
expandable source panel with actual excerpts. Missing URLs/pages remain absent.
Web citations and old history remain compatible. Never infer evidence from
assistant labels or numbered legacy text.
Shared records use the `RetrievalSource` type (native RAGFlow retains
`KnowledgeSource`). Accept raw and `#user-content-knowledge-source-ID`
fragments without disabling sanitizer clobber protection. Validate immutable
tool messages through `createKnowledgeSourceReader` to reuse per-object parses.
Cross-component field bounds live in `contracts/knowledge_sources.v1.json`.
Completed `SubtaskCard` reports read shared evidence only from the matching
`task` ToolMessage after its invocation in the current subagent group, selected
by `findSubtaskResultMessage`. Prompts/earlier steps do not borrow final evidence.
Remount report Markdown when validated source IDs change: Streamdown caches
unchanged text blocks independently of renderer components.

```
Frontend (Next.js) ──▶ LangGraph SDK ──▶ LangGraph Backend (lead_agent)
                                              ├── Sub-Agents
                                              └── Tools & Skills
```

Users create **threads** (conversations), send messages, set thread-scoped `/goal` completion conditions, and receive streamed responses, agent **artifacts** (files/code), **todos** and goal state updates.

### Source Layout (`src/`)

Read [auth ownership and recovery](src/core/auth/AGENTS.md) before changing
`AuthProvider` or `QueryClientProvider`. Auth forms trim emails, not passwords.

See [project structure](README.md#project-structure) for the directory map and
[src/AGENTS.md](src/AGENTS.md) for component and domain ownership.

## Code Style

`core/utils/markdown.ts` reads web-fetch titles from the first nonblank line.
Match zero to three literal spaces before a single `#` followed by an ASCII
space or tab, without trimming indentation; mixed space/tab code blocks must
fall back to the URL. Strip optional closing
hashes with a backwards scan so long fetched titles cannot cause quadratic regex
backtracking. Closing hashes require a preceding space/tab (or an empty title)
and only ASCII spaces/tabs afterward, apart from the terminal CR in CRLF input.
Non-ASCII trailing whitespace must not turn literal hashes into closing syntax.
Keep this local to title extraction rather than changing the shared streamdown
fence parser.

Custom Agent `display_name` is an optional Unicode UI label, edited in
`AgentSettingsDialog`. Use it with a fallback to `name` for gallery/chat text;
keep `name` for React identity, URLs, requests, and runtime `agent_name`.
The 100-code-point budget uses `[...value.trim()].length`, matching Pydantic;
do not use HTML `maxLength`, which counts UTF-16 code units instead.

Custom Agent tool access is edited from the configured names returned by
`GET /api/agent-tool-groups`. Preserve the `null` / `[]` / explicit-list
contract (inherit all / disable all / allowlist), retain missing selected names
as removable entries, and submit `tool_groups` only when the user changes it.
Mark missing names unavailable only after a successful catalog load; loading
and errors preserve neutral labels and removable selections.
When a changed allowlist excludes `knowledge`, send `knowledge_scope: null` in
the same update so a saved retrieval default cannot break run admission. Gate
knowledge selection on both draft and persisted tool access: catalog reads
authorize against the saved agent, so new access must be saved first. Restored
tool selections remain unchanged and must not clear a knowledge default.

Custom Agent portability uses the versioned `deerflow.custom-agent` JSON
document through `core/agents/api.ts`. Keep file parsing client-side only for
previewing the proposed local name; the Gateway is authoritative for schema,
name, model, and conflict validation. Export downloads must never synthesize
runtime state from browser caches.

网页新建智能体用现有会话生成草稿。仅在完整草稿通过预览并获用户确认后调用现有创建接口，以接口返回的已保存配置显示成功。
Failed/exhausted saves restore Save. Fence superseded or unmounted callbacks.
DOM regression: `new-agent-save.dom.test.tsx`.

- **Imports**: Enforced ordering (builtin → external → internal → parent → sibling), alphabetized, newlines between groups. Use inline type imports: `import { type Foo }`.
- **Unused variables**: Prefix with `_`.
- **Class names**: Use `cn()` from `@/lib/utils` for conditional Tailwind classes.
- **Path alias**: `@/*` maps to `src/*`.
- **Components**: `ui/` and `ai-elements/` are generated from registries (Shadcn, MagicUI, React Bits, Vercel AI SDK) — don't manually edit these.

Sidebar customization: `components/workspace/workspace-sidebar-frame.tsx`.
Rail/drawer mount one tree; `useWorkspaceSidebarExpanded` preserves desktop
`SidebarProvider.open`. Keep polling/delete-dialog provider outside that tree.
Reuse stock `Sidebar`; close before link navigation and on pathname changes,
preserving page focus. Dismissal restores the opener or remounted rail trigger.
`WorkspaceSidebarTrigger` owns surface icons/ARIA; keep generated UI unchanged.
Test frame DOM behavior and `tests/e2e/sidebar.spec.ts`.
Agents headers/actions wrap with the rail; sidebar E2E tests cover bounds.

Scheduled-task list search filters the current authorized query result by title or
prompt, composing with status/type filters and thread scope. Selection must derive
from the filtered list so hidden tasks cannot remain actionable. Keep literal
matching in `core/scheduled-tasks/search.ts`; clearing search retains other filters.

Single-run schedule edits retain the mounted task's original `run_at` while its wall time and timezone match. The parent echoes edits through `initial`; retain a stable snapshot and reset the parent draft during render before remounting with a task key when switching tasks. Use the resolved timezone consistently for the snapshot and displayed wall time. Component and scheduled-task E2E tests cover DST folds and timestamp precision.

The scheduled-task schedule input initializes Custom cron from the current
preset and its current fields on every transition into the custom editor.
Do not substitute a daily schedule or restore stale `parts.raw` after preset
edits. Component tests cover emitted specs; browser tests pin unchanged
schedules through the task form's PATCH payload on desktop and mobile.

## Environment

Scheduled-task interval forms preserve the initial `every_seconds` on mount,
timezone changes, and untouched blur. The backend's configurable interval minimum
can be lower than the UI's default 60-second floor. Apply that UI floor only after
an explicit amount/unit edit so editing metadata or duplicating a task cannot
silently change its cadence. Component regressions live in
`tests/unit/components/workspace/scheduled-task-schedule-input.dom.test.tsx`.

Backend API URLs are optional; an nginx proxy is used by default:

```
NEXT_PUBLIC_BACKEND_BASE_URL=http://localhost:8001
NEXT_PUBLIC_LANGGRAPH_BASE_URL=http://localhost:8001/api
```

Leave these unset for the standard `make dev` / Docker flow, where nginx serves the public `/api/langgraph/*` prefix and rewrites it to Gateway's native `/api/*` routes.

`make build-static` emits a standalone read-only demo, copying `.next/static`
and `public`. In static mode, `core/api/static-response.ts` serves Gateway reads
from bundled capabilities and safe installation projections in same-origin
`/mock/api` fixtures; writes and unknown routes fail locally.
The homepage counter uses `/github-stars`, outside Gateway. It reads server-only
`GITHUB_OAUTH_TOKEN` at runtime, caches GitHub data for one hour, and returns 204
when unavailable. From `frontend/`, run `node --env-file=.env
.next/standalone/server.js` to load credentials.

For non-localhost dev access, set `SINOPHARM_DEV_ALLOWED_ORIGINS` to comma-separated
hosts (URLs reduce to hosts). Next's `allowedDevOrigins` gates `/_next/*`, fonts
and HMR; otherwise 403s prevent hydration and interactions, including login.
Production ignores this setting.

One-time schedule input uses `validZonedLocalToUtcIso` to reject wall times that
do not round-trip in the selected timezone. Invalid input emits an empty spec and
localized inline feedback; both create and edit must block submission. Keep this
UI validation separate from the API payload. Preserve the original instant when
wall time and timezone match the mounted snapshot; validate changed inputs, and
restore the exact original timestamp when those edits are reverted.

Wall-time conversion matches the scheduler's `ZoneInfo(fold=0)` policy: choose
the first occurrence of a repeated time and the pre-transition offset for a
skipped time. Stored one-time schedules use that instant for display; the form's
round-trip validation must still reject newly entered skipped times.

## Resources

- [DESIGN.md](DESIGN.md) — tokens, type, components, a11y rules; read before UI work
- [LangGraph Documentation](https://langchain-ai.github.io/langgraph/)
- [LangChain Core Concepts](https://js.langchain.com/docs/concepts)
- [TanStack Query Documentation](https://tanstack.com/query/latest)
- [Next.js App Router](https://nextjs.org/docs/app)

## Contributing

Follow `src/` ownership, add types/error handling and unit/E2E coverage, run
`pnpm check`, and update this guide for architecture, command, or convention changes.

Docs search: `pnpm build` runs `scripts/build-search-index.mjs`: route-based
language, then replace `public/_pagefind/` (generated). `DocsHtmlLang` syncs
runtime language. Only `Header.search` renders search (`Layout search={null}`).
`MobileNav` uses Headless UI `Portal.Group` inside Radix's scroll boundary;
selections close at the same hash too. Pin behavior with DOM and
`tests/e2e/docs-search-mobile.spec.ts` tests; index tests use temporary files.

`pnpm perf:check` measures `/login` in a production build and fixture-backed
workspace routes in a static-demo build. It starts servers on temporary local
ports, measures unique JavaScript/CSS for representative routes, writes
`.next/performance-results.json`, and checks `performance-budgets.json`.
Fix route ownership or split points when over budget; document and review
measured regressions before raising ceilings.

Chat archive is a thread metadata flag (`deerflow_archived === true`), independent
of run status. Sidebar and Chats explicitly request the Gateway's optional
`archived` filter through `searchThreadsByArchive`; the SDK drops this extension,
so use the authenticated REST fetcher. Static demos retain SDK fixture queries.
`core/threads/archive.ts` waits for the write, cancels stale reads, merges only the
owned flag into metadata snapshots, then restarts metadata reads and resets list
pagination. Keep both default and Custom Agent header restore controls in sync.
Pin/archive responses must not merge unrelated metadata flags: out-of-order
organization requests can otherwise roll back each other's confirmed state.
Run-created optimistic snapshots have no archive flag: refresh archive-filtered
lists from the server instead of inserting those snapshots into either view.

### 表格、技能与能力中心

修改 CSV/TSV 预览、技能管理、导入导出、诊断、插件或能力中心前须阅读[对应功能的完整约定](docs/artifact-capability-contracts.md)。复用表格预览器与现有技能组件，区分个人、内置和共享资源，保留归属、下载与管理员权限校验。

<!-- BEGIN:nextjs-agent-rules -->

## This is NOT the Next.js you know

This version has breaking changes — APIs, conventions, and file structure may all differ from your training data. Read the relevant guide in `node_modules/next/dist/docs/` (resolved from this file's directory; in monorepos the `next` package may not be visible from the repo root) before writing any code. Heed deprecation notices.

This block is written and re-added by `next dev` — verify at `node_modules/next/dist/server/lib/generate-agent-files.js`. Removing it from a diff only re-creates the uncommitted change; committing it with your work keeps the tree clean.

<!-- END:nextjs-agent-rules -->

### Shared model settings

系统管理员可在 `?settings=models` 管理全局模型。分级管理员只配置个人偏好。静态演示和其他账号不得请求管理接口。YAML 只读，凭据仅留在编辑器。留空保留原密钥，明确移除才传空串。卸载时取消探测并忽略迟到的响应。提交字段以 `core/models/management.ts` 白名单为准，禁止回传来源及 `has_api_key`。

### Admin user management

账号有效权限中的发布计划诊断面向系统管理员。选择应用、智能体与资源后立即按目标账号复核授权。更改测试条件时清空诊断结果，分别展示计划及可披露结果状态。回归覆盖见 `governance.dom.test.tsx`。

先选应用再选角色，继承与直接授权分开。全局角色页只读汇总，编辑时才请求对应角色和本应用的可选资源。用量先汇总再分页。业务数据只在角色管理授权。

应用与智能体分配复用 AudienceEditor。公司数据范围只在用户管理维护。来源密钥不得回填，字段草稿须独立审核发布。

`/workspace/admin/users` 通过 `core/auth/admin-users.ts` 请求 `/api/v1/admin/users`。开户提交邮箱、初始密码与员工绑定，成功后刷新。身份问答由网关读取本轮登录账号的绑定。菜单和页面执行一致的管理员范围与静态模式检查。用 `userSchema` 校验整表，缺省 disabled 视为启用。PATCH 仅传变更的 system_role、disabled。显示最后一名管理员的 409 原因。旧 users/account 设置链接转到独立页面。

禁用会话的 `account_disabled` 在 SSR `AuthResult`、fetcher 401、`AuthProvider.refreshUser` 统一转到登录页说明原因。直接访问登录页时由 `AuthDisabledContext` 传递 SSR 结果。注册页保留通用后端提示。未认证的布局渲染 `WorkspaceLoginRedirect`，通过 `currentReturnPath()` 保留路径、查询和片段，禁止显示子页面。

### Model reasoning capabilities

`/api/models` projects a per-model `reasoning` contract (issue #5073) beside the
deprecated `supports_thinking` / `supports_reasoning_effort` booleans.
`core/models/reasoning.ts` is the only place that interprets it: it falls back to
the booleans for older Gateways, clamps the chat mode (`getResolvedMode` never
yields `flash` for a required-thinking model), lists the effort options the
composer and the sidecar render, and maps mode presets and remembered values
through the contract's aliases/default (`resolveReasoningEffort`). Effort values
are open strings (`ReasoningEffortValue`), so provider-specific tokens such as
`max` flow through local settings and account preferences unchanged; the custom
agent dialog offers only the intersection with the per-agent `low/medium/high`
schema and blocks new "off" for required-thinking models. Do not read the booleans in
components directly. Legacy `resolveReasoningEffort` keeps only advertised generic
values, dropping provider tokens after a switch; backend requests stay unchanged.
Agent settings omit untouched reasoning, show invalid saved values for clearing,
and require a known model to save a model switch.

## Full-stack plugin UI

Follow [invariants](../docs/full-stack-plugins.md#frontend-implementation-invariants) for
plugin loaders/pages/actions: viewer-bound auth, native actions, i18n and
mount/dispose/abort fencing. Shadow DOM is not a sandbox. Bundled extensions need
typed en/zh `core/extensions/catalog.ts` entries with their namespace.
Catalog entries are not proof of installation or activation.

### Composer references

`components/workspace/mentions/` owns cursor-local `@` detection, the picker,
and atomic references. Render labels as DOM text, never HTML; canonical tokens
preserve draft positions. Submission expands tokens to `@label` and sends up to
16 unique skill IDs in `additional_kwargs.skill_references`; the backend checks
each against the user registry and agent allowlist. The web slash picker lists
only `/goal` and `/compact`; skill selection uses `@`. Legacy typed slash text
continues through normal message submission for backend and channel compatibility.
Project files require confirmed `additional_kwargs.files`. Conversation context
is reconciled from tokens against the current capability and limit. Only successful
discovery may flatten references; pending/errors preserve IDs and block reference
sends, with retry on failure. Polish restores whole labels longest-first in one
pass. Confirmed thread creation seeds metadata before migration; references stay
locked during attachment. Deleting an object removes its context; undo restores
references already attached to the draft. Labels grant no read authority. IME,
caret, thread changes and attachment fences apply to editor and picker. Commit
mention text before restoring focus synchronously; a delayed callback must not
overwrite subsequent typing or caret movement. The `@`
and attachment buttons share the picker.

### Web model provider presets

Settings → Models obtains provider form metadata from the admin-only backend `/api/managed-models/providers`; do not copy endpoints, protocols or adapter maps into the UI. New models need only provider, API key and arbitrary model ID, with server-generated stable names. Custom endpoint fields and legacy edits stay supported. Provider/endpoint changes clear test results and saved-key reuse; omitted keys retain only the same connection. Capability overrides belong in Advanced settings. Successful saves/toggles invalidate both managed-model queries and MODELS_QUERY_KEY so existing chat/Agent selectors refresh. Keep locale text and administrator/static-mode restrictions aligned.

## 智能调度中心

纠错只能携带事件编号，管理员手动填写脱敏问法。控制意图应清空原智能体、技能和应用。监控页将独立验证准确率与线上统计分开显示，缺少验证题或耗时时应保持无数据状态。组合取数、定时回归、上线保护按独立开关保存。

页面入口为 `/workspace/admin/routing`，组件位于 `src/components/workspace/administration/routing`。沿用目录管理接口封装与系统管理员导航。变更样本标签时须同时检查应用、智能体和技能的对应关系。回归用例见 `tests/unit/components/workspace/administration/dispatch.dom.test.tsx`。

### 2026-12-26 业务请求与验收

管理后台和技能工坊分别通过 `AdminCall` 与 `StudioCall` 推导可用路径和请求方法，定义在 `src/core/api/business-routes.ts`。动态参数保留传输前的校验。新增路由后，从后端目录运行 `python scripts/export_openapi.py --verify --ts-output ../frontend/src/core/api/openapi-contract.ts`，在前端目录运行 `node scripts/check-gateway-calls.mjs` 和 `node --test scripts/check-gateway-calls.test.mjs`。生成器和格式化检查应产生一致文本。

调度管理页面展示应用执行、调度命中、实测通过和未验证。权限审计中的回调处置与费用管理中的核账仅面向系统管理员。界面测试见 `tests/unit/components/workspace/administration/reconciliation.dom.test.tsx`。

### 2026-12-27　工作台与管理操作

- 助手切换使用独立会话和草稿身份。交接、订阅、补选和导出均使用网关返回的受限对象，禁止在地址中拼接组织范围或明细。
- 账号列表通过服务端分页查询。跨页保留已选项，修改名单时保留不在当前筛选结果内的成员。批量审批与角色调整分别复核权限。
- 修改订阅、反馈、技能版本或申请入口后，核对 src/handbook 对应章节，刷新生成的网关类型并复测组件与接口契约。
