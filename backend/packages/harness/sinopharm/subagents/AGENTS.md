### Subagent System (`packages/harness/sinopharm/subagents/`)

Drain cleanup; preserve terminal outcomes on cancel.

Accumulate validated ToolMessage knowledge across values frames in
`SubagentResult.knowledge_sources`: at most 100 sources, deduplicated by evidence ID.
Publish before terminal state; retain through compaction. Ordinary `task` forwards
reported handles via a bounded appendix/artifact. Mixed artifacts keep native
RAGFlow snapshots in `knowledge_sources` and shared `retrieval_sources`; pruning
preserves native snapshots. Scan changed message suffixes; reset on compaction or
prefix replacement, and tolerate null frames.

Result-reader tests cover SQLite and isolated TEST_POSTGRES_URI schemas:
submission, completion, reopen and ToolNode continuation, without paid models.
Clean up temporary schemas.

**CSV headers**: `file:<path> csv-columns:["id","name"]` shares authorized file admission/bounded reads. Require UTF-8-encodable decoded names before access. Parse the first logical record: definite header syntax errors are checked negatives even with later rows; truncated quoting/exhausted budgets stay UNVERIFIED. Local read/parse share a cooperative 5s deadline; remote keeps transport timeouts and starts a separate 5s parse deadline after reading. Exact matching/dialect: README.

**JSON**: See README. Authorize before local metadata and reads; inaccessible paths stay UNVERIFIED.

Apply each subagent's prompt overlay after assembling its full SystemMessage.
Registry overrides must not mutate `BUILTIN_SUBAGENTS`.
Direct returns use the compiled tool registry, including middleware tools. Match current-turn IDs in call order; error ToolMessages fail the task with outputs preserved.
Durable batch specs store overlays as JSON and restore them before execution.
`read_batch_item` projects only report/state/acceptance fields after owner and current-thread checks. Positions are immutable submission order; no status filtering. The bounded tool hashes that projection for continuation, detecting completion/retry/cancel changes. It does not persist snapshots, schedule work or expose execution specs; HTTP bulk export stays independent.

Batch evidence uses nullable `result_artifact` (migration 0033), persisted with
successful results under the same lease fence. Full-result exports and selected
browser item reads expose bounded, cited RAG snapshots; compact `list_items`
defers them. Browser reads recheck owner/thread, whitelist fields and bound legacy
IDs/text without provider fetches or a running worker. Count read-time size/source
limit omissions without changing stored evidence. Cancelled, failed and stale
attempts cannot publish evidence; retry clears it. Cover the formatter/step capture
-> worker -> reopened SQLite -> authorized export chain in `tests/test_batch_rag_evidence.py`.
Explicitly enabled nested tasks propagate report-bound omission IDs; filter and
deduplicate at each forwarding boundary before publishing the durable count.

**Remote empty files**: GNU stat's `regular file`/`regular empty file` are regular files. Empty files pass exists/file_written, fail non-empty; reject symlinks, directories, FIFOs.

**Context**: Capture after validation, before setup. Keep genuine replies/hidden clarifications; exclude framework state/unpaired calls; mark unserializable media omitted. Probe block `type` by equality, never set membership. Skip non-string types, including unhashable JSON (`type: []`), with surrounding history intact and no snapshot TypeError. Log one warning per non-string block; intentional reasoning/signature/tool-use exclusions stay quiet.

Native `document` snapshots neutralize reserved tags and input markers in textual
`title`, `context`, text-source `data`, content-source text, and citation prose at
capture time; hidden snapshots bypass input sanitization. Preserve block structure,
citation references, and opaque base64/URL/image sources.

`task` preserves the host incarnation, including null/missing/invalid values; never recapture it.

**Direct runtime shutdown**: `SubagentRuntime.stop()` holds its lifecycle lock through an unbounded service drain; propagate first caller cancellation, chaining service failure. Test terminal outcomes/repeated cancellation in `tests/test_subagent_runtime.py`. Batch stops shield/join one cleanup generation. An item leaving a live run cancels it; `_release_execution` drops the registry entry once terminal (forced after the lease). Restart resets its owner only after success; failed cleanup keeps startup fenced.

**Interrupted usage**: After stream cleanup, publish the collector's final
snapshot on cancellation/timeout; callbacks can precede values chunks.
Cancellation terminalizes before task-stop notification and still propagates;
Sync `execute()` shares the worker's result and publishes FAILED before timeout
cancellation; `execute_async()` publishes TIMED_OUT. First terminal write wins.
Stream cleanup precedes notification; late cancellation cannot replace a timeout.
Parent journals deduplicate by `source_run_id`; batch writes need a live lease.

**Durable batch acceptance**: Normalize optional `batch_task` criteria before
persistence (empty → null; 20 items × 500 neutralized characters) with shared
`normalize_acceptance_criteria`. Completed items use `acceptance_checks` through
`batch_acceptance.py`, with owner-scoped paths, sandbox authorization, and a
renewed client lease. Admission and checks share `parse_file_criterion`; drain
blocking reads before releasing the lease on cancellation. Persist nullable
verdicts through queries and JSONL exports: absent criteria, checker errors,
legacy rows, and failed executions are never implicitly accepted. Acceptance
does not change retry policy.

**Batch lease supervision**: `batch_lease.py` owns one drained heartbeat across tool
assembly, execution and acceptance. Capture a fresh bounded claim owner each pass;
exclude locally active IDs from recovery. Execution requires that explicit token.
Promotion/claim writes fence item and parent status; worker writes fence owner and
active status in SQL. Renewal reports cancellation only for explicit cancel state.
Expiry recovery compares expiry. Keep PostgreSQL locks parent-first and polling bounded
by lease/3. `tests/test_batch_lease_lifecycle.py` covers real SQLite interleavings,
threaded initialization, peer cancellation and renewal drain.

**Built-in Agents**: `general-purpose` (all tools except `task`) and `bash` (command specialist)
**Registry and managed definitions**: Resolve built-ins → `config.yaml custom_agents` → enabled admin-managed definitions → explicit `subagents.agents.<name>` overrides. Managed definitions are deployment-wide, use Custom Agents' `agent_storage.backend`, and remain stored but inactive on built-in/config name collisions. Default Lead Agent sees the full enabled catalog. Snapshot a Custom Agent's `allowed_subagents` into run metadata (`None` = all, `[]` = deny, list = allowlist); enforce it in prompt discovery and `task`, never reload mutable caller policy inside the tool.
**Benefit-based routing policy**: Default to direct execution. Permit `task` only when parallel latency, specialist skill or context isolation clearly outweigh startup, duplicate discovery, synthesis, state conflicts and side effects. Parallel scopes need independent outputs and disjoint mutable state; use the fewest useful agents, reassessing each batch. Bounded sequential delegation requires strong specialist/context benefit. A per-response limit of 1 permits only material specialist/context benefit: omit parallel/multi-batch benefits. Align `lead_agent/prompt.py`, the `task` description and built-in roles. Tests: `test_subagent_routing_prompt.py`, `test_subagent_prompt_security.py`, `test_lead_agent_prompt.py`.
**User-scoped Skills**: Use `get_or_new_user_skill_storage(user_id)` with parent runtime identity (`DEFAULT_USER_ID` only if absent), preserving lead-agent custom-skill shadowing/visibility; never use the global-only catalog.
**Upload-state boundary**: Ordinary `task` delegation snapshots a valid parent `ThreadState.uploaded_files` list at dispatch, deep-copies it across the isolated-loop boundary, seeds it into the child's fresh state, and only then makes `list_uploaded_files` eligible for normal tool-policy filtering. An explicit empty list is valid and must be preserved because it means every upload in the thread is historical for this run. Missing or malformed state fails closed with the tool disabled. Durable `batch_task` execution intentionally keeps the tool disabled: delayed and recovered items have no valid parent-run upload boundary, and supporting that case requires a separate persisted-state contract.
**Knowledge-scope boundary**: `task` and `batch_task` inherit the parent's canonical execution scope, never display data. Batch specs persist it across lease recovery; malformed scope fails. Model input cannot set or broaden it, and shared middleware/retrieval enforce `disabled`.
**Date context (#4781)**: Built-in executions register `SubagentDateContextMiddleware` immediately before `SystemMessageCoalescingMiddleware`. Its one-time `before_agent` injects only a hidden framework `SystemMessage` containing `<current_date>` before the first model call: no `AppConfig.memory`, memory-manager call, task `HumanMessage` rewrite or inherited lead frozen-conversation/midnight lifecycle. Coalescing with the static prompt yields one leading `SystemMessage` for strict providers. Lead-only `DynamicContextMiddleware` retains its date, optional-memory and midnight-update behavior.
**Execution**: Ordinary and durable-batch native subagents share one persistent isolated event loop. Retain loop/thread ownership until the worker stops; bounded joins do not prove termination. Fence submissions during cleanup. After exit, the next submission reaps/closes the old loop under the shutdown lifecycle lock before replacement. Gateway/embedded startup installs one process-wide async FIFO admission controller (default 3 running, bounded queue). Direct `create_sinopharm_agent` callers may pass a caller-owned `SubagentRuntime`; reuse it across graphs so bound `task`, optional batch tools/service, middleware limits and `SubagentExecutor` share one controller without global YAML. Start owned batch services before graph construction; stop them at application shutdown. Waiters hold no scheduler thread; cancellation/timeout release queue/slot ownership.
**Shared sandbox execution lifecycle** (#5128): Admitted subagents carry stable task-derived `sandbox_lease_owner_id` and `sandbox_command_scope_id` in runtime context. Middleware retains each execution on the lead thread's provider client; only the final holder performs pending release. Rollback/fork-restored children bind non-releasing holders on the parent's live client, fence parent parking, and own their command scope; without an inherited client, acquire normally. AIO maps each scope to an explicit persistent shell session: children run concurrently, while commands within one child stay ordered. Shield and drain `asyncio.to_thread` sandbox tools across repeated cancellation before holder cleanup; cancelled workers must neither re-admit released owners nor outlive execution. Close the LangGraph stream before releasing sandbox leases or notifying task stop. Slow cooperative cleanup keeps results non-terminal and retains capacity and sandbox leases; warnings are diagnostic. Hard timeouts publish `TIMED_OUT` immediately; `execution_done_event` records full teardown and gates registry removal. Batch finalization waits at most 60s, then records the published outcome with normal retry policy; idempotent work may overlap late cleanup. Retain resources until teardown actually finishes. Bounded usage-tail cleaners must request registry removal even when their wait expires. Ordinary `task` delivers usage on the parent loop. Middleware releases normally; the executor repeats release idempotently in `finally` for errors, cancellation and timeout.
**Concurrency and total delegation cap**: Ordinary `task` concurrency is resolved once as the minimum of the per-run request, the startup-frozen `subagent_runtime.max_running`, and the schema safety ceiling (1-64), then shared by the lead prompt and `SubagentLimitMiddleware`. Hot reloads must not make either layer advertise more capacity than the already-created process controller; a changed startup-only value takes effect only after restart. The same middleware separately enforces `subagents.max_total_per_run` (default 6, config schema 1-50, runtime override `max_total_subagents` clamped to the same range) against current-run entries in the durable delegation ledger, so a long lead-agent run cannot bypass concurrency limits by launching repeated legal-sized batches at each planning checkpoint, but historical delegations from previous runs in the same thread do not consume the new run's budget. Explicit `batch_task` work does not consume or relax that ordinary-run ledger: its persisted total/live/running limits live under `subagent_batches`. Gateway `run_agent()` and embedded `SinopharmClient.stream()` both provide a per-invocation `run_id` in runtime context; `SinopharmClient.stream()` also tags its input `HumanMessage` with that same id so durable-context capture can identify the current request boundary. Gateway resume paths may not append a new `HumanMessage`, so the worker also exposes the pre-run checkpoint's message ids in runtime context; durable-context capture uses that as the current-run boundary and never re-tags older task calls as the resumed run. When no delegation slots remain, task calls are stripped, provider raw tool-call metadata is synced, `finish_reason` is forced to `stop`, and a visible "subagent delegation limit" note is appended so the agent can synthesize already-collected results. Default subagent timeout `subagents.timeout_seconds=1800` (30 min) and built-in `general-purpose` `max_turns=150`.
**Flow**: `task()` → `SubagentExecutor` → shared slot → polling/SSE. Explicit `batch_task()` → durable rows → lease-based batch service (`subagents/batch_service.py`, Gateway or direct runtime) → same executor/slots → bounded result and owner-scoped API/JSONL. Batch mode is explicit, never inferred from prompt size. Queue rejection/timeout releases the lease without an item attempt; execution failure/expired leases consume one. User cancellation terminalizes nonterminal items and clears leases, fencing stale workers. Resolve background cancellation under `_background_tasks_lock`, then call `Future.cancel()` outside it because callbacks may reacquire the lock. `task_started` includes the effective model. `SubagentTokenCollector` publishes cumulative usage after each LLM response; `task_running` updates cards without double-counting. Terminal ToolMessage metadata (`subagent_model_name`, `subagent_token_usage`) and `subagent.end` preserve model/usage after reload; absent usage stays absent. Resolve one `AppConfig` snapshot (explicit or `get_app_config()`) for assembly, deferred setup, and receipt harvesting; `verification.receipts_enabled=false` holds on both construction paths. Harvest terminal receipts before `try_set_terminal` under the result lock so polling cannot see terminal status without metadata. Each values chunk updates the latest harvest state and publishes receipts before cooperative cancellation. Cancellation/failure scans current ToolMessages; completion uses the bounded ledger snapshot attached to returned assistant text, including max-turn partials. Missing/malformed completed snapshots yield no receipts, preventing omitted receipts from validating citations. Cancellation/timeouts retain the latest streamed evidence.
**Report contract (RFC #4651 PR3)**: `report_contract.py` owns the prompt-layer text that makes Layer 1 receipt verification non-inert. `SubagentExecutor._build_initial_state` appends `build_report_contract_section(receipts_enabled=...)` to every subagent's consolidated `SystemMessage` — built-in and custom alike — requiring `[rN tool_name]` citations (from the Tool receipts ledger) for action claims, verifiable handles (absolute path, URL, ID, HTTP status) for deliverables, and explicit reporting of failures; the citation clause follows `verification.receipts_enabled`, and the citation example derives from the single-owner `format_citation`/`receipt_id` so prompt text cannot drift from the verifier. The `task` tool hands lead-supplied `acceptance_criteria` to the `SubagentExecutor` constructor, which appends them via `render_acceptance_criteria_block(...)` to the task `HumanMessage` (stripped, capped at 20 items × 500 chars, each entry neutralized) — the untrusted channel `InputSanitizationMiddleware` escapes and boundary-frames, matching their model-supplied provenance. The subagent's `SystemMessage` never carries criterion text; it gets only the framework-owned `build_acceptance_criteria_system_note(...)` pointer naming the list's location and authority, so natural-language injection inside a criterion cannot gain system-channel priority over framework instructions. Deterministic leaf checking is a separate layer.
**Acceptance checklist (RFC #4651 PR4)** 修改 `acceptance_checks.py`、任务验收或历史回放前，先读[验收清单完整约定](../../../../docs/subagent-acceptance-contracts.md)。保留路径、用途和证据校验、输出上限、取消语义与旧版任务兼容性。


**Acceptance checklist path portability**: Paths are host-independent and raw `..` fails closed. Drive/UNC absolutes retain their class across `ntpath` normalization and cannot cross the root; drive-relative, shell-dependent provider/PSDrive, and POSIX-rooted `cd` on Windows are unprovable. Selection overlap separates pytest node IDs, normalizes safe `.`/duplicate separators, rejects `..`, and applies Windows casing to drive, UNC, PSDrive, or Windows-context paths; provider-qualified drive/UNC roots remain paths until a later node-ID split. POSIX paths and all node IDs keep their required case sensitivity. Ambiguous trailing-dot/space or 8.3 components, different volume IDs, cross-family pairs, and absolute/relative PSDrive pairs fail closed without execution/filesystem provenance; only same-volume, same-root-form paths compare lexically. Without shell provenance, raw commands reject backslashes; cmd `%VAR%`/`!VAR!`, `^`, `#`; Bash braces/tilde; and PowerShell splatting, typographic quotes, or unquoted parentheses. A lone `%` remains eligible. POSIX-only markers must short-circuit on Windows because pytest evaluates them at import.
**JVM test evidence**: Build-success banners do not establish `tests_passed`.
Require complete Maven or Gradle count summaries with consistent nonnegative
counters and a non-skipped test. Failure/error counters take precedence;
empty/all-skipped modules contribute no proof but do not veto tested modules.
These summaries also participate in the command/output attribution guard.

Cargo: complete positive siblings permit empty targets. All-empty/ignored or bare banners stay UNVERIFIED; failures win.
Unittest needs complete counts with ordinary passes; uppercase OK is not Go output. Failures win.
Node TAP/spec acceptance uses complete, consistent tests/suites/pass/fail/cancelled/skipped/todo counters.
Normalize ANSI SGR for evidence matching and the output-attribution guard.
TAP `ok N` points are not Go package passes; skip/todo-only runs supply no proof.
Failures/cancellations win, and the normal command/output admission guards still apply.
The executor calls `summarize_test_output` on the complete ToolMessage before
tail slicing and retains `test_summary` (`passed`/`failed`/`unverified`). The checker
uses this stamp only after its normal admission guards; legacy entries fall back
to their tail. Complete Node counters outrank loose pass/fail log text; independently shaped
sibling runner summaries still count. Preserve pytest warnings/duration suffixes and Go
per-case PASS/FAIL/SKIP records when filtering sibling evidence; an all-skipped
Go package must not gain proof merely from its `ok` banner. Full-output stamps are cached per execution
by tool-call ID and unchanged content; changed content is reclassified. The cache
is invocation-local and pruned to the newest 20 retained executions, so values
chunks do not repeatedly run full-output regexes or retain compacted logs.
Bounded diagnostic tails drop their first partial physical line when slicing
cuts a line; otherwise a long test label can lose its reporter prefix.

**Events**: `task_started`, `task_running`, `task_completed`/`task_failed`/`task_timed_out`
**Handled LLM failures**: `LLMErrorHandlingMiddleware` deliberately converts provider/model exceptions into an `AIMessage` so the graph can end cleanly, stamping `additional_kwargs.deerflow_error_fallback=true` plus error metadata. Clean graph termination does not imply subagent success: `SubagentExecutor` inspects the last assistant message at terminalization and maps a marked fallback to `SubagentStatus.FAILED`, which then emits `task_failed` and the existing structured `subagent_error`. Only the marker is authoritative — error-looking assistant prose without it remains a normal completed result, so neither the executor nor frontend parses display text as a status protocol.
**Guardrail caps & `stop_reason` (#3875)**: Keep normal statuses and expose caps
through additive `stop_reason`, never a new status enum.
- `turn_budget.py::resolve_recursion_limit` scales `max_turns` by the assembled
  graph depth; `test_subagent_turn_budget.py` checks the compiled graph.
  `_aexecute` catches `GraphRecursionError` before generic exceptions.
- `build_subagent_runtime_middlewares` installs `TokenBudgetMiddleware` from
  `subagents.token_budget`: default 1,000,000 tokens with summarization enabled,
  2,000,000 otherwise; explicit budgets win. Warn at 0.7, stop at 1.0.
- `LoopDetectionMiddleware` detects repeated identical call sets or repeated
  tool types with varying arguments. Token/loop hard stops strip tool calls,
  force `finish_reason="stop"`, and request a final answer without raising.

`_aexecute` duck-types every middleware's per-run `consume_stop_reason(run_id)`
and uses the first non-`None` reason. Usable final answers or turn-cap partials
remain `completed` with `token_capped|turn_capped|loop_capped|model_length_capped`; a turn cap without
usable work is `failed` with `turn_capped`. `SubagentResult.stop_reason` flows
through `_task_result_command`, `format_subagent_result_message` (capped labels),
and `make_subagent_additional_kwargs` (`subagent_stop_reason` alongside status).
The durable ledger retains the reason and tells the lead to reuse partial work,
retry tighter, or raise `max_turns`/`token_budget`.
Keep `contracts/subagent_status_contract.json` v2, `subagents/status_contract.py`
and frontend `subtask-result.ts` aligned; `test_status_values_match_contract` and
`test_stop_reason_values_match_contract` pin compatibility. Older consumers ignore
the additive field; do not restore `MAX_TURNS_REACHED`/`max_turns_reached`.

**Context compaction (#3875, #4039, #4040)**: `build_subagent_runtime_middlewares`
uses the lead's shared `summarization` switch, trigger, keep, model and prompt.
Place `DurableContextMiddleware` immediately before `SinopharmSummarizationMiddleware`
with the lead's skills path/read-tool settings. Project `ThreadState.summary_text`
into the next request as guarded hidden human data, not a persisted message; this
prevents assistant/tool-only retained history from breaking strict providers.
Always place `SystemMessageCoalescingMiddleware` last/innermost, even without
summarization, merging the static prompt and durable authority contract into one
leading system message. Use `skip_memory_flush=True`: subagents share the parent's
thread ID and must not flush their internal turns into its durable memory.
Subagent summarization follows the guard trio (the lead's precedes it); its
`before_model`-only hook must not disturb `after_model`/`consume_stop_reason`.

**Step capture & persistence (#3779, #3875)**: `step_events.py::capture_new_step_messages`
captures every new AI/ToolMessage in each values tail, including multi-call ToolNode
outputs. When compaction uses `RemoveMessage(id=REMOVE_ALL_MESSAGES)` and
`total < processed_count`, reset the cursor to the new tail; `capture_step_message`
deduplicates by ID/content so later steps survive without replaying old ones.
`runtime/runs/worker.py::_SubagentEventBuffer` stores `task_*` as
`subagent.start|step|end` in `RunEventStore`, category `subagent`, task ID in metadata.
Use `put_batch` at terminal end, `FLUSH_THRESHOLD`, and worker `finally`; per-step
`put()` takes a per-thread advisory lock on the hot loop. `subagent_run_event`
requires a nonempty task ID; running events also need a nonnegative integer
message index and a message object. `build_subagent_step` caps text and serialized
tool arguments at `SUBAGENT_STEP_MAX_CHARS`, with `truncated`/`args_truncated` flags.
Keep these events out of `list_messages`. Backfill via `list_events(task_id,
after_seq)`: filter `metadata["task_id"]` in SQL with
`event_metadata["task_id"].as_string()` or in memory for JSONL/memory stores,
using the existing run index. This pages one task without a run-wide limit
truncating its tail. Keep `step_events.py` pure and unit-tested.

**Deferred MCP tools** (if `tool_search.enabled`): `SubagentExecutor._build_initial_state` applies the subagent name allow/deny list and assembly-time authorization before calling the shared `assemble_deferred_tools`, appends the `tool_search` tool, injects the `<available-deferred-tools>` section into the subagent's `SystemMessage`, and threads the setup to `_create_agent`, which attaches `McpRoutingMiddleware` (when PR1 routing metadata matches deferred tools) before `DeferredToolFilterMiddleware` through `build_subagent_runtime_middlewares(...)`. Skill `allowed-tools` is compatibility metadata and never removes or blocks a promoted business tool; the authorization Guardrail on the same chain still denies genuinely unauthorized tools. Subagents thus withhold full MCP schemas until promotion, same as the lead agent; each task run gets a fresh `ThreadState` so promotion is isolated per run
**Checkpointer isolation**: Subagent graphs are compiled with `checkpointer=False` to avoid inheriting the parent run's checkpointer, since subagents are one-shot and never resume.
**Checkpoint lineage / stream isolation**: `_aexecute` deliberately omits checkpoint-coordinate keys (`thread_id`, `checkpoint_ns`, `checkpoint_id`, `checkpoint_map`) from the child `RunnableConfig`. LangGraph must inherit those coordinates from the copied parent ContextVar so the delegated graph retains a non-root subgraph namespace; explicitly re-supplying even the same parent `thread_id` starts a new root lineage on LangGraph 1.2.6+ and can route child AI/tool frames into the parent `messages` stream. Sinopharm business components still receive the parent `thread_id` through `runtime.context`, which is the preferred lookup path for sandbox, middleware, and attribution code. Regression coverage in `tests/test_subagent_executor.py::TestSubagentCheckpointLineage` keeps the invocation-contract assertion active on every supported version and version-gates the production-shaped parent-stream test to LangGraph 1.2.6+, where the leak exists.

**Isolated-loop callback boundary**: sync delegation from an active event loop and `execute_async()` copy the ambient ContextVars into the persistent subagent loop so checkpoint lineage, user identity, tracing context, tags, metadata, and LangGraph's namespaced message-stream handler survive. Before submission, `_copy_isolated_subagent_context()` copies the callback manager/list and removes only handlers marked `deerflow_loop_bound`; `RunJournal` carries that marker because it owns parent-loop tasks and a SQL store/pool. LangGraph merges inherited callbacks with the child run's explicit `SubagentTokenCollector`/tracing callbacks, so letting `RunJournal` cross loops causes duplicate accounting and `Future attached to a different loop` failures, while dropping the whole callback chain silently removes child token frames. Do not replace the boundary with a blank `Context`; the inherited checkpoint namespace and framework stream callback are required by the stream-isolation contract above.

Loop-detection, deferred-tool-promotion, and tool-progress audit records cross this boundary through one narrow exception. `task_tool` captures the parent loop and passes a `_ParentLoopMiddlewareRecorderProxy` to `SubagentExecutor`, which installs separate context keys and schedules `record_middleware` on the journal's owner loop. The proxy also owns the execution-local atomic promotion claim that deduplicates parallel `tool_search` calls. Other middleware consumers never see `__run_journal`. Close the shared proxy once before `task` returns to fence late events and drain accepted appends before completion capture. Only the proxy crosses loops; do not broaden it or call the event store from a subagent loop. Durable batch subagents have no parent journal and do not use this bridge.

**Deferred cleanup and final usage delivery (#5069)**: Unexpected task-tool poller exit schedules registry cleanup on the persistent subagent loop via `run_on_isolated_subagent_loop()`, so caller-loop teardown cannot cancel it. Capture the parent report loop during unwind (polling timeout continues the run; generic poller errors become ToolMessages). `_deliver_final_usage_report` sends final usage back with `call_soon_threadsafe`.
Never call `record_external_llm_usage_records` from the persistent loop or `to_thread`: journal counters use unlocked read-modify-write operations, and completion iterates `_tokens_by_model`. Capture only the resolved usage recorder, IDs and report loop, not the whole `runtime`; cleanup can retain them for the full poll budget. If the parent loop has closed after synchronous `asyncio.run`, drop the report because completion is already persisted. Log the execution ID and unaccounted record count at info before removing the registry entry; those records have no other owner.
