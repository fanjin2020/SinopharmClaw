// 由 backend/scripts/export_openapi.py 自动生成，请勿手工编辑。
// 更新命令：make openapi-types；CI 漂移校验：make openapi-check

export interface GatewayRouteOperation {
  readonly methods: readonly string[];
  readonly operationIds: readonly string[];
}

export const GATEWAY_OPENAPI_PATHS = {
  "/api/agent-tool-groups": {
    methods: ["GET"],
    operationIds: ["list_agent_tool_groups_api_agent_tool_groups_get"],
  },
  "/api/agents": {
    methods: ["GET", "POST"],
    operationIds: [
      "list_agents_api_agents_get",
      "create_agent_endpoint_api_agents_post",
    ],
  },
  "/api/agents/check": {
    methods: ["GET"],
    operationIds: ["check_agent_name_api_agents_check_get"],
  },
  "/api/agents/import": {
    methods: ["POST"],
    operationIds: ["import_agent_package_api_agents_import_post"],
  },
  "/api/agents/{name}": {
    methods: ["DELETE", "GET", "PUT"],
    operationIds: [
      "delete_agent_api_agents__name__delete",
      "get_agent_api_agents__name__get",
      "update_agent_api_agents__name__put",
    ],
  },
  "/api/agents/{name}/assignments": {
    methods: ["GET", "PUT"],
    operationIds: [
      "get_agent_assignments_api_agents__name__assignments_get",
      "set_agent_assignments_api_agents__name__assignments_put",
    ],
  },
  "/api/agents/{name}/export": {
    methods: ["GET"],
    operationIds: ["export_agent_package_api_agents__name__export_get"],
  },
  "/api/assistants/search": {
    methods: ["POST"],
    operationIds: ["search_assistants_api_assistants_search_post"],
  },
  "/api/assistants/{assistant_id}": {
    methods: ["GET"],
    operationIds: ["get_assistant_compat_api_assistants__assistant_id__get"],
  },
  "/api/assistants/{assistant_id}/graph": {
    methods: ["GET"],
    operationIds: [
      "get_assistant_graph_api_assistants__assistant_id__graph_get",
    ],
  },
  "/api/assistants/{assistant_id}/schemas": {
    methods: ["GET"],
    operationIds: [
      "get_assistant_schemas_api_assistants__assistant_id__schemas_get",
    ],
  },
  "/api/capabilities/catalog": {
    methods: ["GET"],
    operationIds: ["catalog_api_capabilities_catalog_get"],
  },
  "/api/capabilities/installations": {
    methods: ["POST"],
    operationIds: ["install_api_capabilities_installations_post"],
  },
  "/api/capabilities/installations/{adapter}": {
    methods: ["GET"],
    operationIds: [
      "installations_api_capabilities_installations__adapter__get",
    ],
  },
  "/api/channels/": {
    methods: ["GET"],
    operationIds: ["get_channels_status_api_channels__get"],
  },
  "/api/channels/connections": {
    methods: ["GET"],
    operationIds: ["get_channel_connections_api_channels_connections_get"],
  },
  "/api/channels/connections/{connection_id}": {
    methods: ["DELETE"],
    operationIds: [
      "disconnect_channel_connection_api_channels_connections__connection_id__delete",
    ],
  },
  "/api/channels/notification-preferences": {
    methods: ["GET", "PATCH"],
    operationIds: [
      "get_preferences_api_channels_notification_preferences_get",
      "patch_preferences_api_channels_notification_preferences_patch",
    ],
  },
  "/api/channels/providers": {
    methods: ["GET"],
    operationIds: ["get_channel_providers_api_channels_providers_get"],
  },
  "/api/channels/wechat/qr-login": {
    methods: ["POST"],
    operationIds: ["start_wechat_qr_login_api_channels_wechat_qr_login_post"],
  },
  "/api/channels/wechat/qr-login/{session_id}": {
    methods: ["DELETE"],
    operationIds: [
      "cancel_wechat_qr_login_api_channels_wechat_qr_login__session_id__delete",
    ],
  },
  "/api/channels/wechat/qr-login/{session_id}/poll": {
    methods: ["POST"],
    operationIds: [
      "poll_wechat_qr_login_api_channels_wechat_qr_login__session_id__poll_post",
    ],
  },
  "/api/channels/{name}/restart": {
    methods: ["POST"],
    operationIds: ["restart_channel_api_channels__name__restart_post"],
  },
  "/api/channels/{provider}/connect": {
    methods: ["POST"],
    operationIds: [
      "connect_channel_provider_api_channels__provider__connect_post",
    ],
  },
  "/api/channels/{provider}/runtime-config": {
    methods: ["DELETE", "POST"],
    operationIds: [
      "disconnect_channel_provider_runtime_api_channels__provider__runtime_config_delete",
      "configure_channel_provider_runtime_api_channels__provider__runtime_config_post",
    ],
  },
  "/api/console/runs": {
    methods: ["GET"],
    operationIds: ["console_runs_api_console_runs_get"],
  },
  "/api/console/stats": {
    methods: ["GET"],
    operationIds: ["console_stats_api_console_stats_get"],
  },
  "/api/console/usage": {
    methods: ["GET"],
    operationIds: ["console_usage_api_console_usage_get"],
  },
  "/api/features": {
    methods: ["GET"],
    operationIds: ["list_features_api_features_get"],
  },
  "/api/input-polish": {
    methods: ["POST"],
    operationIds: ["polish_input_api_input_polish_post"],
  },
  "/api/integrations/lark/auth/complete": {
    methods: ["POST"],
    operationIds: [
      "complete_lark_browser_auth_api_integrations_lark_auth_complete_post",
    ],
  },
  "/api/integrations/lark/auth/start": {
    methods: ["POST"],
    operationIds: [
      "start_lark_browser_auth_api_integrations_lark_auth_start_post",
    ],
  },
  "/api/integrations/lark/config/complete": {
    methods: ["POST"],
    operationIds: [
      "complete_lark_app_config_api_integrations_lark_config_complete_post",
    ],
  },
  "/api/integrations/lark/config/credentials": {
    methods: ["POST"],
    operationIds: [
      "switch_lark_app_credentials_api_integrations_lark_config_credentials_post",
    ],
  },
  "/api/integrations/lark/config/start": {
    methods: ["POST"],
    operationIds: [
      "start_lark_app_config_api_integrations_lark_config_start_post",
    ],
  },
  "/api/integrations/lark/install": {
    methods: ["POST"],
    operationIds: ["install_lark_api_integrations_lark_install_post"],
  },
  "/api/integrations/lark/status": {
    methods: ["GET"],
    operationIds: ["get_lark_status_api_integrations_lark_status_get"],
  },
  "/api/knowledge/capabilities": {
    methods: ["GET"],
    operationIds: ["knowledge_capabilities_api_knowledge_capabilities_get"],
  },
  "/api/knowledge/retrieval-catalog/datasets": {
    methods: ["GET"],
    operationIds: [
      "list_retrieval_catalog_datasets_api_knowledge_retrieval_catalog_datasets_get",
    ],
  },
  "/api/knowledge/retrieval-catalog/datasets/{dataset_id}/documents": {
    methods: ["GET"],
    operationIds: [
      "list_retrieval_catalog_documents_api_knowledge_retrieval_catalog_datasets__dataset_id__documents_get",
    ],
  },
  "/api/managed-models": {
    methods: ["GET", "PUT"],
    operationIds: [
      "list_managed_models_api_managed_models_get",
      "save_model_api_managed_models_put",
    ],
  },
  "/api/managed-models/providers": {
    methods: ["GET"],
    operationIds: ["list_model_providers_api_managed_models_providers_get"],
  },
  "/api/managed-models/test": {
    methods: ["POST"],
    operationIds: ["test_model_api_managed_models_test_post"],
  },
  "/api/mcp/cache/reset": {
    methods: ["POST"],
    operationIds: ["reset_mcp_tools_cache_endpoint_api_mcp_cache_reset_post"],
  },
  "/api/mcp/config": {
    methods: ["GET", "PATCH", "PUT"],
    operationIds: [
      "get_mcp_configuration_api_mcp_config_get",
      "update_mcp_server_state_api_mcp_config_patch",
      "update_mcp_configuration_api_mcp_config_put",
    ],
  },
  "/api/mcp/config/server": {
    methods: ["PUT"],
    operationIds: ["update_mcp_server_api_mcp_config_server_put"],
  },
  "/api/mcp/config/servers": {
    methods: ["POST"],
    operationIds: ["create_mcp_servers_api_mcp_config_servers_post"],
  },
  "/api/mcp/config/servers/{server_name}": {
    methods: ["DELETE"],
    operationIds: [
      "delete_mcp_server_api_mcp_config_servers__server_name__delete",
    ],
  },
  "/api/mcp/personal/config": {
    methods: ["GET", "PATCH"],
    operationIds: [
      "get_configuration_api_mcp_personal_config_get",
      "update_state_api_mcp_personal_config_patch",
    ],
  },
  "/api/mcp/personal/config/server": {
    methods: ["PUT"],
    operationIds: ["update_server_api_mcp_personal_config_server_put"],
  },
  "/api/mcp/personal/config/servers": {
    methods: ["POST"],
    operationIds: ["create_servers_api_mcp_personal_config_servers_post"],
  },
  "/api/mcp/personal/config/servers/{server_name}": {
    methods: ["DELETE"],
    operationIds: [
      "delete_server_api_mcp_personal_config_servers__server_name__delete",
    ],
  },
  "/api/memory": {
    methods: ["DELETE", "GET"],
    operationIds: [
      "clear_memory_api_memory_delete",
      "get_memory_api_memory_get",
    ],
  },
  "/api/memory/config": {
    methods: ["GET"],
    operationIds: ["get_memory_config_endpoint_api_memory_config_get"],
  },
  "/api/memory/export": {
    methods: ["GET"],
    operationIds: ["export_memory_api_memory_export_get"],
  },
  "/api/memory/facts": {
    methods: ["POST"],
    operationIds: ["create_memory_fact_endpoint_api_memory_facts_post"],
  },
  "/api/memory/facts/{fact_id}": {
    methods: ["DELETE", "PATCH"],
    operationIds: [
      "delete_memory_fact_endpoint_api_memory_facts__fact_id__delete",
      "update_memory_fact_endpoint_api_memory_facts__fact_id__patch",
    ],
  },
  "/api/memory/import": {
    methods: ["POST"],
    operationIds: ["import_memory_api_memory_import_post"],
  },
  "/api/memory/reload": {
    methods: ["POST"],
    operationIds: ["reload_memory_api_memory_reload_post"],
  },
  "/api/memory/status": {
    methods: ["GET"],
    operationIds: ["get_memory_status_api_memory_status_get"],
  },
  "/api/models": {
    methods: ["GET"],
    operationIds: ["list_models_api_models_get"],
  },
  "/api/models/resolve": {
    methods: ["POST"],
    operationIds: ["resolve_model_selection_api_models_resolve_post"],
  },
  "/api/models/{model_name}": {
    methods: ["GET"],
    operationIds: ["get_model_api_models__model_name__get"],
  },
  "/api/plugins": {
    methods: ["GET"],
    operationIds: ["list_plugins_api_plugins_get"],
  },
  "/api/plugins/diagnostics": {
    methods: ["GET"],
    operationIds: ["plugin_diagnostics_api_plugins_diagnostics_get"],
  },
  "/api/plugins/modules/{module}/{revision}.mjs": {
    methods: ["GET"],
    operationIds: [
      "plugin_module_api_plugins_modules__module___revision__mjs_get",
    ],
  },
  "/api/plugins/{namespace}/actions/{action_name}": {
    methods: ["POST"],
    operationIds: [
      "invoke_plugin_action_api_plugins__namespace__actions__action_name__post",
    ],
  },
  "/api/plugins/{namespace}/assets/{revision}/{path}": {
    methods: ["GET"],
    operationIds: [
      "plugin_asset_api_plugins__namespace__assets__revision___path__get",
    ],
  },
  "/api/projects": {
    methods: ["GET", "POST"],
    operationIds: [
      "list_projects_api_projects_get",
      "create_project_api_projects_post",
    ],
  },
  "/api/projects/config": {
    methods: ["GET"],
    operationIds: ["get_projects_config_api_projects_config_get"],
  },
  "/api/projects/{project_id}": {
    methods: ["DELETE", "GET", "PATCH"],
    operationIds: [
      "delete_project_api_projects__project_id__delete",
      "get_project_api_projects__project_id__get",
      "patch_project_api_projects__project_id__patch",
    ],
  },
  "/api/projects/{project_id}/archive": {
    methods: ["POST"],
    operationIds: ["archive_project_api_projects__project_id__archive_post"],
  },
  "/api/projects/{project_id}/documents": {
    methods: ["GET", "POST"],
    operationIds: [
      "list_project_documents_api_projects__project_id__documents_get",
      "upload_project_document_api_projects__project_id__documents_post",
    ],
  },
  "/api/projects/{project_id}/documents/from-thread": {
    methods: ["POST"],
    operationIds: [
      "promote_thread_file_to_shelf_api_projects__project_id__documents_from_thread_post",
    ],
  },
  "/api/projects/{project_id}/documents/{document_id}": {
    methods: ["DELETE"],
    operationIds: [
      "delete_project_document_api_projects__project_id__documents__document_id__delete",
    ],
  },
  "/api/projects/{project_id}/documents/{document_id}/attach-to-thread/{thread_id}":
    {
      methods: ["POST"],
      operationIds: [
        "attach_project_document_to_thread_api_projects__project_id__documents__document_id__attach_to_thread__thread_id__post",
      ],
    },
  "/api/projects/{project_id}/documents/{document_id}/content": {
    methods: ["GET"],
    operationIds: [
      "get_project_document_content_api_projects__project_id__documents__document_id__content_get",
    ],
  },
  "/api/projects/{project_id}/restore": {
    methods: ["POST"],
    operationIds: ["restore_project_api_projects__project_id__restore_post"],
  },
  "/api/projects/{project_id}/thread-files": {
    methods: ["GET"],
    operationIds: [
      "list_project_thread_files_api_projects__project_id__thread_files_get",
    ],
  },
  "/api/projects/{project_id}/threads": {
    methods: ["GET"],
    operationIds: [
      "list_project_threads_api_projects__project_id__threads_get",
    ],
  },
  "/api/runs/stream": {
    methods: ["POST"],
    operationIds: ["stateless_stream_api_runs_stream_post"],
  },
  "/api/runs/wait": {
    methods: ["POST"],
    operationIds: ["stateless_wait_api_runs_wait_post"],
  },
  "/api/runs/{run_id}/feedback": {
    methods: ["GET"],
    operationIds: ["run_feedback_api_runs__run_id__feedback_get"],
  },
  "/api/runs/{run_id}/messages": {
    methods: ["GET"],
    operationIds: ["run_messages_api_runs__run_id__messages_get"],
  },
  "/api/scheduled-tasks": {
    methods: ["GET", "POST"],
    operationIds: [
      "list_scheduled_tasks_api_scheduled_tasks_get",
      "create_scheduled_task_api_scheduled_tasks_post",
    ],
  },
  "/api/scheduled-tasks/preview-cron": {
    methods: ["POST"],
    operationIds: [
      "preview_cron_schedule_api_scheduled_tasks_preview_cron_post",
    ],
  },
  "/api/scheduled-tasks/{task_id}": {
    methods: ["DELETE", "GET", "PATCH"],
    operationIds: [
      "delete_scheduled_task_api_scheduled_tasks__task_id__delete",
      "get_scheduled_task_api_scheduled_tasks__task_id__get",
      "update_scheduled_task_api_scheduled_tasks__task_id__patch",
    ],
  },
  "/api/scheduled-tasks/{task_id}/pause": {
    methods: ["POST"],
    operationIds: [
      "pause_scheduled_task_api_scheduled_tasks__task_id__pause_post",
    ],
  },
  "/api/scheduled-tasks/{task_id}/resume": {
    methods: ["POST"],
    operationIds: [
      "resume_scheduled_task_api_scheduled_tasks__task_id__resume_post",
    ],
  },
  "/api/scheduled-tasks/{task_id}/runs": {
    methods: ["GET"],
    operationIds: [
      "list_scheduled_task_runs_api_scheduled_tasks__task_id__runs_get",
    ],
  },
  "/api/scheduled-tasks/{task_id}/trigger": {
    methods: ["POST"],
    operationIds: [
      "trigger_scheduled_task_api_scheduled_tasks__task_id__trigger_post",
    ],
  },
  "/api/skill-mutations/operations": {
    methods: ["GET"],
    operationIds: ["list_operations_api_skill_mutations_operations_get"],
  },
  "/api/skill-mutations/operations/{operation_id}": {
    methods: ["GET"],
    operationIds: [
      "get_operation_api_skill_mutations_operations__operation_id__get",
    ],
  },
  "/api/skill-mutations/operations/{operation_id}/recover": {
    methods: ["POST"],
    operationIds: [
      "recover_operation_api_skill_mutations_operations__operation_id__recover_post",
    ],
  },
  "/api/skill-mutations/owners/{owner_id}/recover": {
    methods: ["POST"],
    operationIds: [
      "recover_owner_api_skill_mutations_owners__owner_id__recover_post",
    ],
  },
  "/api/skills": {
    methods: ["GET"],
    operationIds: ["list_skills_api_skills_get"],
  },
  "/api/skills/custom": {
    methods: ["GET"],
    operationIds: ["list_custom_skills_api_skills_custom_get"],
  },
  "/api/skills/custom/{skill_name}": {
    methods: ["DELETE", "GET", "PUT"],
    operationIds: [
      "delete_custom_skill_api_skills_custom__skill_name__delete",
      "get_custom_skill_api_skills_custom__skill_name__get",
      "update_custom_skill_api_skills_custom__skill_name__put",
    ],
  },
  "/api/skills/custom/{skill_name}/export": {
    methods: ["GET"],
    operationIds: [
      "download_custom_skill_export_api_skills_custom__skill_name__export_get",
    ],
  },
  "/api/skills/custom/{skill_name}/export-manifest": {
    methods: ["GET"],
    operationIds: [
      "preview_custom_skill_export_api_skills_custom__skill_name__export_manifest_get",
    ],
  },
  "/api/skills/custom/{skill_name}/history": {
    methods: ["GET"],
    operationIds: [
      "get_custom_skill_history_api_skills_custom__skill_name__history_get",
    ],
  },
  "/api/skills/custom/{skill_name}/rollback": {
    methods: ["POST"],
    operationIds: [
      "rollback_custom_skill_api_skills_custom__skill_name__rollback_post",
    ],
  },
  "/api/skills/diagnostics/custom": {
    methods: ["GET"],
    operationIds: [
      "list_custom_skill_diagnostics_api_skills_diagnostics_custom_get",
    ],
  },
  "/api/skills/document/{skill_name}": {
    methods: ["GET"],
    operationIds: ["skill_document_api_skills_document__skill_name__get"],
  },
  "/api/skills/install": {
    methods: ["POST"],
    operationIds: ["install_skill_api_skills_install_post"],
  },
  "/api/skills/install/upload": {
    methods: ["POST"],
    operationIds: ["upload_and_install_skill_api_skills_install_upload_post"],
  },
  "/api/skills/library": {
    methods: ["GET"],
    operationIds: ["skill_library_api_skills_library_get"],
  },
  "/api/skills/library/{skill_name}": {
    methods: ["DELETE", "POST"],
    operationIds: [
      "change_builtin_api_skills_library__skill_name__delete",
      "change_builtin_api_skills_library__skill_name__post",
    ],
  },
  "/api/skills/reload": {
    methods: ["POST"],
    operationIds: ["reload_skills_api_skills_reload_post"],
  },
  "/api/skills/vault/{skill_name}/{action}": {
    methods: ["POST"],
    operationIds: ["private_skill_api_skills_vault__skill_name___action__post"],
  },
  "/api/skills/{skill_name}": {
    methods: ["GET", "PUT"],
    operationIds: [
      "get_skill_api_skills__skill_name__get",
      "update_skill_api_skills__skill_name__put",
    ],
  },
  "/api/subagents": {
    methods: ["GET", "POST"],
    operationIds: [
      "list_subagents_api_subagents_get",
      "create_managed_subagent_api_subagents_post",
    ],
  },
  "/api/subagents/{name}": {
    methods: ["DELETE", "PUT"],
    operationIds: [
      "delete_managed_subagent_api_subagents__name__delete",
      "update_managed_subagent_api_subagents__name__put",
    ],
  },
  "/api/suggestions/config": {
    methods: ["GET"],
    operationIds: ["get_suggestions_config_api_suggestions_config_get"],
  },
  "/api/thread-activity": {
    methods: ["GET"],
    operationIds: ["list_thread_activity_api_thread_activity_get"],
  },
  "/api/threads": {
    methods: ["POST"],
    operationIds: ["create_thread_api_threads_post"],
  },
  "/api/threads/search": {
    methods: ["POST"],
    operationIds: ["search_threads_api_threads_search_post"],
  },
  "/api/threads/{thread_id}": {
    methods: ["DELETE", "GET", "PATCH"],
    operationIds: [
      "delete_thread_data_api_threads__thread_id__delete",
      "get_thread_api_threads__thread_id__get",
      "patch_thread_api_threads__thread_id__patch",
    ],
  },
  "/api/threads/{thread_id}/artifacts/{path}": {
    methods: ["GET", "PUT"],
    operationIds: [
      "get_artifact_api_threads__thread_id__artifacts__path__get",
      "update_artifact_api_threads__thread_id__artifacts__path__put",
    ],
  },
  "/api/threads/{thread_id}/branches": {
    methods: ["POST"],
    operationIds: ["branch_thread_api_threads__thread_id__branches_post"],
  },
  "/api/threads/{thread_id}/browser/navigate": {
    methods: ["POST"],
    operationIds: [
      "navigate_browser_api_threads__thread_id__browser_navigate_post",
    ],
  },
  "/api/threads/{thread_id}/compact": {
    methods: ["POST"],
    operationIds: ["compact_thread_api_threads__thread_id__compact_post"],
  },
  "/api/threads/{thread_id}/goal": {
    methods: ["DELETE", "GET", "PUT"],
    operationIds: [
      "clear_thread_goal_api_threads__thread_id__goal_delete",
      "get_thread_goal_api_threads__thread_id__goal_get",
      "set_thread_goal_api_threads__thread_id__goal_put",
    ],
  },
  "/api/threads/{thread_id}/history": {
    methods: ["POST"],
    operationIds: ["get_thread_history_api_threads__thread_id__history_post"],
  },
  "/api/threads/{thread_id}/mcp-tasks": {
    methods: ["GET"],
    operationIds: ["list_mcp_tasks_api_threads__thread_id__mcp_tasks_get"],
  },
  "/api/threads/{thread_id}/mcp-tasks/{task_id}": {
    methods: ["GET"],
    operationIds: [
      "get_mcp_task_api_threads__thread_id__mcp_tasks__task_id__get",
    ],
  },
  "/api/threads/{thread_id}/mcp-tasks/{task_id}/cancel": {
    methods: ["POST"],
    operationIds: [
      "cancel_mcp_task_api_threads__thread_id__mcp_tasks__task_id__cancel_post",
    ],
  },
  "/api/threads/{thread_id}/messages": {
    methods: ["GET"],
    operationIds: ["list_thread_messages_api_threads__thread_id__messages_get"],
  },
  "/api/threads/{thread_id}/messages/page": {
    methods: ["GET"],
    operationIds: [
      "list_thread_messages_page_api_threads__thread_id__messages_page_get",
    ],
  },
  "/api/threads/{thread_id}/move": {
    methods: ["POST"],
    operationIds: ["move_thread_api_threads__thread_id__move_post"],
  },
  "/api/threads/{thread_id}/read": {
    methods: ["POST"],
    operationIds: ["mark_thread_read_api_threads__thread_id__read_post"],
  },
  "/api/threads/{thread_id}/report": {
    methods: ["GET"],
    operationIds: ["export_answer_report_api_threads__thread_id__report_get"],
  },
  "/api/threads/{thread_id}/runs": {
    methods: ["GET", "POST"],
    operationIds: [
      "list_runs_api_threads__thread_id__runs_get",
      "create_run_api_threads__thread_id__runs_post",
    ],
  },
  "/api/threads/{thread_id}/runs/edit-regenerate/prepare": {
    methods: ["POST"],
    operationIds: [
      "prepare_edit_regenerate_run_api_threads__thread_id__runs_edit_regenerate_prepare_post",
    ],
  },
  "/api/threads/{thread_id}/runs/page": {
    methods: ["GET"],
    operationIds: ["list_runs_page_api_threads__thread_id__runs_page_get"],
  },
  "/api/threads/{thread_id}/runs/regenerate/prepare": {
    methods: ["POST"],
    operationIds: [
      "prepare_regenerate_run_api_threads__thread_id__runs_regenerate_prepare_post",
    ],
  },
  "/api/threads/{thread_id}/runs/stream": {
    methods: ["POST"],
    operationIds: ["stream_run_api_threads__thread_id__runs_stream_post"],
  },
  "/api/threads/{thread_id}/runs/wait": {
    methods: ["POST"],
    operationIds: ["wait_run_api_threads__thread_id__runs_wait_post"],
  },
  "/api/threads/{thread_id}/runs/{run_id}": {
    methods: ["GET"],
    operationIds: ["get_run_api_threads__thread_id__runs__run_id__get"],
  },
  "/api/threads/{thread_id}/runs/{run_id}/artifacts/archive": {
    methods: ["GET", "POST"],
    operationIds: [
      "get_run_artifact_archive_manifest_api_threads__thread_id__runs__run_id__artifacts_archive_get",
      "create_run_artifact_archive_api_threads__thread_id__runs__run_id__artifacts_archive_post",
    ],
  },
  "/api/threads/{thread_id}/runs/{run_id}/cancel": {
    methods: ["POST"],
    operationIds: [
      "cancel_run_api_threads__thread_id__runs__run_id__cancel_post",
    ],
  },
  "/api/threads/{thread_id}/runs/{run_id}/events": {
    methods: ["GET"],
    operationIds: [
      "list_run_events_api_threads__thread_id__runs__run_id__events_get",
    ],
  },
  "/api/threads/{thread_id}/runs/{run_id}/feedback": {
    methods: ["DELETE", "GET", "POST", "PUT"],
    operationIds: [
      "delete_run_feedback_api_threads__thread_id__runs__run_id__feedback_delete",
      "list_feedback_api_threads__thread_id__runs__run_id__feedback_get",
      "create_feedback_api_threads__thread_id__runs__run_id__feedback_post",
      "upsert_feedback_api_threads__thread_id__runs__run_id__feedback_put",
    ],
  },
  "/api/threads/{thread_id}/runs/{run_id}/feedback/stats": {
    methods: ["GET"],
    operationIds: [
      "feedback_stats_api_threads__thread_id__runs__run_id__feedback_stats_get",
    ],
  },
  "/api/threads/{thread_id}/runs/{run_id}/feedback/{feedback_id}": {
    methods: ["DELETE"],
    operationIds: [
      "delete_feedback_api_threads__thread_id__runs__run_id__feedback__feedback_id__delete",
    ],
  },
  "/api/threads/{thread_id}/runs/{run_id}/join": {
    methods: ["GET"],
    operationIds: ["join_run_api_threads__thread_id__runs__run_id__join_get"],
  },
  "/api/threads/{thread_id}/runs/{run_id}/messages": {
    methods: ["GET"],
    operationIds: [
      "list_run_messages_api_threads__thread_id__runs__run_id__messages_get",
    ],
  },
  "/api/threads/{thread_id}/runs/{run_id}/stream": {
    methods: ["GET", "POST"],
    operationIds: [
      "stream_existing_run_api_threads__thread_id__runs__run_id__stream_get",
      "stream_existing_run_api_threads__thread_id__runs__run_id__stream_post",
    ],
  },
  "/api/threads/{thread_id}/runs/{run_id}/workspace-changes": {
    methods: ["GET"],
    operationIds: [
      "get_run_workspace_changes_api_threads__thread_id__runs__run_id__workspace_changes_get",
    ],
  },
  "/api/threads/{thread_id}/scheduled-task-events": {
    methods: ["GET"],
    operationIds: [
      "list_thread_scheduled_task_events_api_threads__thread_id__scheduled_task_events_get",
    ],
  },
  "/api/threads/{thread_id}/scheduled-tasks": {
    methods: ["GET"],
    operationIds: [
      "list_thread_scheduled_tasks_api_threads__thread_id__scheduled_tasks_get",
    ],
  },
  "/api/threads/{thread_id}/state": {
    methods: ["GET", "POST"],
    operationIds: [
      "get_thread_state_api_threads__thread_id__state_get",
      "update_thread_state_api_threads__thread_id__state_post",
    ],
  },
  "/api/threads/{thread_id}/subagent-batches": {
    methods: ["GET"],
    operationIds: ["list_batches_api_threads__thread_id__subagent_batches_get"],
  },
  "/api/threads/{thread_id}/subagent-batches/{batch_id}": {
    methods: ["GET"],
    operationIds: [
      "get_batch_api_threads__thread_id__subagent_batches__batch_id__get",
    ],
  },
  "/api/threads/{thread_id}/subagent-batches/{batch_id}/cancel": {
    methods: ["POST"],
    operationIds: [
      "cancel_batch_api_threads__thread_id__subagent_batches__batch_id__cancel_post",
    ],
  },
  "/api/threads/{thread_id}/subagent-batches/{batch_id}/items": {
    methods: ["GET"],
    operationIds: [
      "list_batch_items_api_threads__thread_id__subagent_batches__batch_id__items_get",
    ],
  },
  "/api/threads/{thread_id}/subagent-batches/{batch_id}/items/{item_id}/retry":
    {
      methods: ["POST"],
      operationIds: [
        "retry_batch_item_api_threads__thread_id__subagent_batches__batch_id__items__item_id__retry_post",
      ],
    },
  "/api/threads/{thread_id}/subagent-batches/{batch_id}/items/{position}": {
    methods: ["GET"],
    operationIds: [
      "get_batch_item_api_threads__thread_id__subagent_batches__batch_id__items__position__get",
    ],
  },
  "/api/threads/{thread_id}/subagent-batches/{batch_id}/pause": {
    methods: ["POST"],
    operationIds: [
      "pause_batch_api_threads__thread_id__subagent_batches__batch_id__pause_post",
    ],
  },
  "/api/threads/{thread_id}/subagent-batches/{batch_id}/results.jsonl": {
    methods: ["GET"],
    operationIds: [
      "export_batch_results_api_threads__thread_id__subagent_batches__batch_id__results_jsonl_get",
    ],
  },
  "/api/threads/{thread_id}/subagent-batches/{batch_id}/resume": {
    methods: ["POST"],
    operationIds: [
      "resume_batch_api_threads__thread_id__subagent_batches__batch_id__resume_post",
    ],
  },
  "/api/threads/{thread_id}/suggestions": {
    methods: ["POST"],
    operationIds: [
      "generate_suggestions_api_threads__thread_id__suggestions_post",
    ],
  },
  "/api/threads/{thread_id}/token-usage": {
    methods: ["GET"],
    operationIds: [
      "thread_token_usage_api_threads__thread_id__token_usage_get",
    ],
  },
  "/api/threads/{thread_id}/uploads": {
    methods: ["POST"],
    operationIds: ["upload_files_api_threads__thread_id__uploads_post"],
  },
  "/api/threads/{thread_id}/uploads/limits": {
    methods: ["GET"],
    operationIds: [
      "get_upload_limits_api_threads__thread_id__uploads_limits_get",
    ],
  },
  "/api/threads/{thread_id}/uploads/list": {
    methods: ["GET"],
    operationIds: [
      "list_uploaded_files_api_threads__thread_id__uploads_list_get",
    ],
  },
  "/api/threads/{thread_id}/uploads/{filename}": {
    methods: ["DELETE"],
    operationIds: [
      "delete_uploaded_file_api_threads__thread_id__uploads__filename__delete",
    ],
  },
  "/api/trash/documents": {
    methods: ["GET"],
    operationIds: ["list_trash_documents_api_trash_documents_get"],
  },
  "/api/trash/documents/{document_id}/purge": {
    methods: ["POST"],
    operationIds: [
      "purge_trash_document_api_trash_documents__document_id__purge_post",
    ],
  },
  "/api/trash/documents/{document_id}/restore": {
    methods: ["POST"],
    operationIds: [
      "restore_trash_document_api_trash_documents__document_id__restore_post",
    ],
  },
  "/api/trash/purge": {
    methods: ["POST"],
    operationIds: ["empty_trash_api_trash_purge_post"],
  },
  "/api/user-profile": {
    methods: ["GET", "PUT"],
    operationIds: [
      "get_user_profile_api_user_profile_get",
      "update_user_profile_api_user_profile_put",
    ],
  },
  "/api/v1/access-requests": {
    methods: ["GET"],
    operationIds: ["my_requests_api_v1_access_requests_get"],
  },
  "/api/v1/access-requests/{key}": {
    methods: ["POST"],
    operationIds: ["submit_request_api_v1_access_requests__key__post"],
  },
  "/api/v1/admin/access-requests": {
    methods: ["GET", "POST"],
    operationIds: [
      "queue_api_v1_admin_access_requests_get",
      "open_request_api_v1_admin_access_requests_post",
    ],
  },
  "/api/v1/admin/access-requests/options": {
    methods: ["GET"],
    operationIds: ["request_options_api_v1_admin_access_requests_options_get"],
  },
  "/api/v1/admin/access-requests/{key}": {
    methods: ["POST"],
    operationIds: ["review_request_api_v1_admin_access_requests__key__post"],
  },
  "/api/v1/admin/access-timeline": {
    methods: ["GET"],
    operationIds: ["access_history_api_v1_admin_access_timeline_get"],
  },
  "/api/v1/admin/agents": {
    methods: ["GET", "POST"],
    operationIds: [
      "list_managed_agents_api_v1_admin_agents_get",
      "new_agent_api_v1_admin_agents_post",
    ],
  },
  "/api/v1/admin/agents/{agent_id}": {
    methods: ["DELETE", "PUT"],
    operationIds: [
      "delete_managed_agent_api_v1_admin_agents__agent_id__delete",
      "edit_managed_agent_api_v1_admin_agents__agent_id__put",
    ],
  },
  "/api/v1/admin/agents/{agent_id}/editor": {
    methods: ["GET"],
    operationIds: ["editor_api_v1_admin_agents__agent_id__editor_get"],
  },
  "/api/v1/admin/agents/{agent_id}/grants": {
    methods: ["PUT"],
    operationIds: ["grant_agent_api_v1_admin_agents__agent_id__grants_put"],
  },
  "/api/v1/admin/agents/{agent_id}/versions/{key}": {
    methods: ["GET", "POST"],
    operationIds: [
      "preview_version_api_v1_admin_agents__agent_id__versions__key__get",
      "release_agent_api_v1_admin_agents__agent_id__versions__key__post",
    ],
  },
  "/api/v1/admin/applications": {
    methods: ["GET", "POST"],
    operationIds: [
      "list_apps_api_v1_admin_applications_get",
      "create_app_api_v1_admin_applications_post",
    ],
  },
  "/api/v1/admin/applications/api-catalog": {
    methods: ["POST"],
    operationIds: ["import_api_api_v1_admin_applications_api_catalog_post"],
  },
  "/api/v1/admin/applications/{aid}": {
    methods: ["PUT"],
    operationIds: ["update_app_api_v1_admin_applications__aid__put"],
  },
  "/api/v1/admin/applications/{aid}/database-targets": {
    methods: ["PUT"],
    operationIds: [
      "authorize_target_api_v1_admin_applications__aid__database_targets_put",
    ],
  },
  "/api/v1/admin/applications/{aid}/health": {
    methods: ["GET"],
    operationIds: ["health_api_v1_admin_applications__aid__health_get"],
  },
  "/api/v1/admin/applications/{aid}/joint": {
    methods: ["GET", "POST"],
    operationIds: [
      "joint_api_v1_admin_applications__aid__joint_get",
      "create_api_v1_admin_applications__aid__joint_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/joint/proposals/{key}/draft": {
    methods: ["POST"],
    operationIds: [
      "draft_from_proposal_api_v1_admin_applications__aid__joint_proposals__key__draft_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/joint/{key}": {
    methods: ["PUT"],
    operationIds: ["edit_api_v1_admin_applications__aid__joint__key__put"],
  },
  "/api/v1/admin/applications/{aid}/joint/{key}/preview/monthly": {
    methods: ["GET", "POST"],
    operationIds: [
      "describe_api_v1_admin_applications__aid__joint__key__preview_monthly_get",
      "read_api_v1_admin_applications__aid__joint__key__preview_monthly_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/joint/{key}/{action}": {
    methods: ["POST"],
    operationIds: [
      "change_api_v1_admin_applications__aid__joint__key___action__post",
    ],
  },
  "/api/v1/admin/applications/{aid}/quality": {
    methods: ["GET"],
    operationIds: ["quality_api_v1_admin_applications__aid__quality_get"],
  },
  "/api/v1/admin/applications/{aid}/quality/cases": {
    methods: ["POST"],
    operationIds: [
      "new_case_api_v1_admin_applications__aid__quality_cases_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/quality/cases/{key}/{action}": {
    methods: ["POST"],
    operationIds: [
      "test_case_api_v1_admin_applications__aid__quality_cases__key___action__post",
    ],
  },
  "/api/v1/admin/applications/{aid}/quality/review/{key}": {
    methods: ["POST"],
    operationIds: [
      "review_api_v1_admin_applications__aid__quality_review__key__post",
    ],
  },
  "/api/v1/admin/applications/{aid}/quality/terms/{key}/remove": {
    methods: ["POST"],
    operationIds: [
      "remove_term_api_v1_admin_applications__aid__quality_terms__key__remove_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources": {
    methods: ["POST"],
    operationIds: [
      "create_source_api_v1_admin_applications__aid__sources_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}": {
    methods: ["PUT"],
    operationIds: [
      "update_source_api_v1_admin_applications__aid__sources__sid__put",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/advice": {
    methods: ["POST"],
    operationIds: [
      "suggestions_api_v1_admin_applications__aid__sources__sid__advice_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/breakdowns": {
    methods: ["GET", "POST"],
    operationIds: [
      "options_api_v1_admin_applications__aid__sources__sid__breakdowns_get",
      "trial_api_v1_admin_applications__aid__sources__sid__breakdowns_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/browse": {
    methods: ["POST"],
    operationIds: [
      "browse_database_api_v1_admin_applications__aid__sources__sid__browse_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/closing": {
    methods: ["GET", "PUT"],
    operationIds: [
      "detail_api_v1_admin_applications__aid__sources__sid__closing_get",
      "approve_api_v1_admin_applications__aid__sources__sid__closing_put",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/closing/confirm": {
    methods: ["POST"],
    operationIds: [
      "confirm_api_v1_admin_applications__aid__sources__sid__closing_confirm_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/closing/probe": {
    methods: ["POST"],
    operationIds: [
      "probe_api_v1_admin_applications__aid__sources__sid__closing_probe_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/concepts": {
    methods: ["GET"],
    operationIds: [
      "versioned_terms_api_v1_admin_applications__aid__sources__sid__concepts_get",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/dictionary-workbook": {
    methods: ["GET"],
    operationIds: [
      "download_api_v1_admin_applications__aid__sources__sid__dictionary_workbook_get",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/dictionary-workbook/preview":
    {
      methods: ["POST"],
      operationIds: [
        "preview_api_v1_admin_applications__aid__sources__sid__dictionary_workbook_preview_post",
      ],
    },
  "/api/v1/admin/applications/{aid}/sources/{sid}/draft": {
    methods: ["PUT"],
    operationIds: [
      "save_draft_api_v1_admin_applications__aid__sources__sid__draft_put",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/drift-check": {
    methods: ["POST"],
    operationIds: [
      "drift_check_api_v1_admin_applications__aid__sources__sid__drift_check_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/governance": {
    methods: ["PUT"],
    operationIds: [
      "update_governance_api_v1_admin_applications__aid__sources__sid__governance_put",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/impact": {
    methods: ["GET", "POST"],
    operationIds: [
      "preview_impact_api_v1_admin_applications__aid__sources__sid__impact_get",
      "publishing_impact_api_v1_admin_applications__aid__sources__sid__impact_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/inspect": {
    methods: ["POST"],
    operationIds: [
      "inspect_rules_api_v1_admin_applications__aid__sources__sid__inspect_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/knowledge": {
    methods: ["GET", "PUT"],
    operationIds: [
      "draft_api_v1_admin_applications__aid__sources__sid__knowledge_get",
      "publish_api_v1_admin_applications__aid__sources__sid__knowledge_put",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/learn": {
    methods: ["POST"],
    operationIds: [
      "learn_source_api_v1_admin_applications__aid__sources__sid__learn_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/learning-jobs": {
    methods: ["POST"],
    operationIds: [
      "learning_job_api_v1_admin_applications__aid__sources__sid__learning_jobs_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/lineage": {
    methods: ["GET"],
    operationIds: [
      "lineage_api_v1_admin_applications__aid__sources__sid__lineage_get",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/mapping-check": {
    methods: ["POST"],
    operationIds: [
      "check_mapping_api_v1_admin_applications__aid__sources__sid__mapping_check_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/metric-preview": {
    methods: ["GET", "POST"],
    operationIds: [
      "options_api_v1_admin_applications__aid__sources__sid__metric_preview_get",
      "trial_api_v1_admin_applications__aid__sources__sid__metric_preview_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/profile": {
    methods: ["POST"],
    operationIds: [
      "profile_source_api_v1_admin_applications__aid__sources__sid__profile_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/profile-benchmark": {
    methods: ["POST"],
    operationIds: [
      "profile_benchmark_source_api_v1_admin_applications__aid__sources__sid__profile_benchmark_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/recommend": {
    methods: ["POST"],
    operationIds: [
      "semantic_columns_api_v1_admin_applications__aid__sources__sid__recommend_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/remap": {
    methods: ["GET"],
    operationIds: [
      "remaps_api_v1_admin_applications__aid__sources__sid__remap_get",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/remap/apply": {
    methods: ["POST"],
    operationIds: [
      "apply_api_v1_admin_applications__aid__sources__sid__remap_apply_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/remap/preview": {
    methods: ["POST"],
    operationIds: [
      "preview_api_v1_admin_applications__aid__sources__sid__remap_preview_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/remove": {
    methods: ["POST"],
    operationIds: [
      "remove_source_api_v1_admin_applications__aid__sources__sid__remove_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/selection": {
    methods: ["PUT"],
    operationIds: [
      "select_tables_api_v1_admin_applications__aid__sources__sid__selection_put",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/shadow-cases": {
    methods: ["GET"],
    operationIds: [
      "shadow_cases_api_v1_admin_applications__aid__sources__sid__shadow_cases_get",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/shadow-regression": {
    methods: ["POST"],
    operationIds: [
      "shadow_api_v1_admin_applications__aid__sources__sid__shadow_regression_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/shadow-regression/batch": {
    methods: ["POST"],
    operationIds: [
      "shadow_batch_api_v1_admin_applications__aid__sources__sid__shadow_regression_batch_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/trial": {
    methods: ["POST"],
    operationIds: [
      "trial_api_v1_admin_applications__aid__sources__sid__trial_post",
    ],
  },
  "/api/v1/admin/applications/{aid}/sources/{sid}/verify": {
    methods: ["POST"],
    operationIds: [
      "verify_source_api_v1_admin_applications__aid__sources__sid__verify_post",
    ],
  },
  "/api/v1/admin/audit": {
    methods: ["GET"],
    operationIds: ["events_api_v1_admin_audit_get"],
  },
  "/api/v1/admin/audit-readers/{user_id}": {
    methods: ["PUT"],
    operationIds: ["set_reader_api_v1_admin_audit_readers__user_id__put"],
  },
  "/api/v1/admin/billing": {
    methods: ["GET"],
    operationIds: ["monthly_api_v1_admin_billing_get"],
  },
  "/api/v1/admin/billing/calls/{run_id}": {
    methods: ["GET"],
    operationIds: ["model_calls_api_v1_admin_billing_calls__run_id__get"],
  },
  "/api/v1/admin/billing/close": {
    methods: ["POST"],
    operationIds: ["settle_api_v1_admin_billing_close_post"],
  },
  "/api/v1/admin/billing/prices": {
    methods: ["POST"],
    operationIds: ["set_price_api_v1_admin_billing_prices_post"],
  },
  "/api/v1/admin/billing/review": {
    methods: ["POST"],
    operationIds: ["review_charge_api_v1_admin_billing_review_post"],
  },
  "/api/v1/admin/billing/vendor": {
    methods: ["GET"],
    operationIds: ["vendor_history_api_v1_admin_billing_vendor_get"],
  },
  "/api/v1/admin/billing/vendor/import": {
    methods: ["POST"],
    operationIds: [
      "import_vendor_bill_api_v1_admin_billing_vendor_import_post",
    ],
  },
  "/api/v1/admin/billing/vendor/preview": {
    methods: ["POST"],
    operationIds: ["vendor_preview_api_v1_admin_billing_vendor_preview_post"],
  },
  "/api/v1/admin/billing/vendor/{check_id}/resolve": {
    methods: ["POST"],
    operationIds: [
      "resolve_vendor_check_api_v1_admin_billing_vendor__check_id__resolve_post",
    ],
  },
  "/api/v1/admin/channel-deliveries": {
    methods: ["GET", "POST"],
    operationIds: [
      "deliveries_api_v1_admin_channel_deliveries_get",
      "resolve_delivery_api_v1_admin_channel_deliveries_post",
    ],
  },
  "/api/v1/admin/database-sources": {
    methods: ["GET", "POST"],
    operationIds: [
      "list_sources_api_v1_admin_database_sources_get",
      "create_source_api_v1_admin_database_sources_post",
    ],
  },
  "/api/v1/admin/database-sources/authorization/companies": {
    methods: ["GET"],
    operationIds: [
      "list_companies_for_authorization_api_v1_admin_database_sources_authorization_companies_get",
    ],
  },
  "/api/v1/admin/database-sources/authorization/users/{user_id}": {
    methods: ["GET", "PUT"],
    operationIds: [
      "get_user_database_authorization_api_v1_admin_database_sources_authorization_users__user_id__get",
      "update_user_database_authorization_api_v1_admin_database_sources_authorization_users__user_id__put",
    ],
  },
  "/api/v1/admin/database-sources/system-hr": {
    methods: ["PUT"],
    operationIds: [
      "save_system_source_api_v1_admin_database_sources_system_hr_put",
    ],
  },
  "/api/v1/admin/database-sources/system-hr/verify": {
    methods: ["GET"],
    operationIds: [
      "verify_system_source_api_v1_admin_database_sources_system_hr_verify_get",
    ],
  },
  "/api/v1/admin/directory": {
    methods: ["GET"],
    operationIds: ["list_directory_api_v1_admin_directory_get"],
  },
  "/api/v1/admin/directory/accounts/{user_id}": {
    methods: ["PUT"],
    operationIds: [
      "edit_account_api_v1_admin_directory_accounts__user_id__put",
    ],
  },
  "/api/v1/admin/directory/employees": {
    methods: ["GET"],
    operationIds: ["employee_search_api_v1_admin_directory_employees_get"],
  },
  "/api/v1/admin/directory/role-batches/apply": {
    methods: ["POST"],
    operationIds: [
      "apply_roles_api_v1_admin_directory_role_batches_apply_post",
    ],
  },
  "/api/v1/admin/directory/role-batches/preview": {
    methods: ["POST"],
    operationIds: [
      "preview_roles_api_v1_admin_directory_role_batches_preview_post",
    ],
  },
  "/api/v1/admin/directory/role-batches/undo": {
    methods: ["POST"],
    operationIds: ["undo_roles_api_v1_admin_directory_role_batches_undo_post"],
  },
  "/api/v1/admin/directory/role-resources": {
    methods: ["GET"],
    operationIds: [
      "list_role_resources_api_v1_admin_directory_role_resources_get",
    ],
  },
  "/api/v1/admin/directory/roles": {
    methods: ["GET", "POST"],
    operationIds: [
      "list_roles_api_v1_admin_directory_roles_get",
      "create_role_api_v1_admin_directory_roles_post",
    ],
  },
  "/api/v1/admin/directory/roles/{key}": {
    methods: ["DELETE", "GET", "PUT"],
    operationIds: [
      "remove_role_api_v1_admin_directory_roles__key__delete",
      "read_role_api_v1_admin_directory_roles__key__get",
      "update_role_api_v1_admin_directory_roles__key__put",
    ],
  },
  "/api/v1/admin/directory/search": {
    methods: ["POST"],
    operationIds: ["account_search_api_v1_admin_directory_search_post"],
  },
  "/api/v1/admin/dispatch": {
    methods: ["GET"],
    operationIds: ["dashboard_api_v1_admin_dispatch_get"],
  },
  "/api/v1/admin/dispatch/activate": {
    methods: ["POST"],
    operationIds: ["activate_api_v1_admin_dispatch_activate_post"],
  },
  "/api/v1/admin/dispatch/adapters": {
    methods: ["POST"],
    operationIds: ["register_api_v1_admin_dispatch_adapters_post"],
  },
  "/api/v1/admin/dispatch/agent-stats": {
    methods: ["GET"],
    operationIds: ["agent_stats_api_v1_admin_dispatch_agent_stats_get"],
  },
  "/api/v1/admin/dispatch/corrections/{event_id}": {
    methods: ["POST"],
    operationIds: [
      "correction_api_v1_admin_dispatch_corrections__event_id__post",
    ],
  },
  "/api/v1/admin/dispatch/diagnostics": {
    methods: ["GET"],
    operationIds: ["diagnostics_view_api_v1_admin_dispatch_diagnostics_get"],
  },
  "/api/v1/admin/dispatch/diagnostics/queue": {
    methods: ["POST"],
    operationIds: [
      "build_reviews_api_v1_admin_dispatch_diagnostics_queue_post",
    ],
  },
  "/api/v1/admin/dispatch/diagnostics/review/{key}": {
    methods: ["POST"],
    operationIds: [
      "close_review_api_v1_admin_dispatch_diagnostics_review__key__post",
    ],
  },
  "/api/v1/admin/dispatch/dpo-pairs": {
    methods: ["GET"],
    operationIds: ["pairs_api_v1_admin_dispatch_dpo_pairs_get"],
  },
  "/api/v1/admin/dispatch/dpo-pairs/approve": {
    methods: ["POST"],
    operationIds: ["review_pairs_api_v1_admin_dispatch_dpo_pairs_approve_post"],
  },
  "/api/v1/admin/dispatch/dpo-pairs/export": {
    methods: ["POST"],
    operationIds: ["export_pairs_api_v1_admin_dispatch_dpo_pairs_export_post"],
  },
  "/api/v1/admin/dispatch/eval-runs/{model_id}": {
    methods: ["GET", "POST"],
    operationIds: [
      "report_api_v1_admin_dispatch_eval_runs__model_id__get",
      "evaluate_api_v1_admin_dispatch_eval_runs__model_id__post",
    ],
  },
  "/api/v1/admin/dispatch/evaluate-offline": {
    methods: ["POST"],
    operationIds: [
      "evaluate_offline_api_v1_admin_dispatch_evaluate_offline_post",
    ],
  },
  "/api/v1/admin/dispatch/evolve/run": {
    methods: ["POST"],
    operationIds: ["evolve_api_v1_admin_dispatch_evolve_run_post"],
  },
  "/api/v1/admin/dispatch/experiment": {
    methods: ["POST"],
    operationIds: ["compare_features_api_v1_admin_dispatch_experiment_post"],
  },
  "/api/v1/admin/dispatch/generate": {
    methods: ["POST"],
    operationIds: ["generate_api_v1_admin_dispatch_generate_post"],
  },
  "/api/v1/admin/dispatch/metrics": {
    methods: ["GET"],
    operationIds: ["metrics_api_v1_admin_dispatch_metrics_get"],
  },
  "/api/v1/admin/dispatch/policy": {
    methods: ["PUT"],
    operationIds: ["policy_api_v1_admin_dispatch_policy_put"],
  },
  "/api/v1/admin/dispatch/preview": {
    methods: ["POST"],
    operationIds: ["preview_api_v1_admin_dispatch_preview_post"],
  },
  "/api/v1/admin/dispatch/rollback": {
    methods: ["POST"],
    operationIds: ["rollback_api_v1_admin_dispatch_rollback_post"],
  },
  "/api/v1/admin/dispatch/samples": {
    methods: ["POST"],
    operationIds: ["add_sample_api_v1_admin_dispatch_samples_post"],
  },
  "/api/v1/admin/dispatch/samples/approve": {
    methods: ["POST"],
    operationIds: [
      "approve_samples_api_v1_admin_dispatch_samples_approve_post",
    ],
  },
  "/api/v1/admin/dispatch/samples/import": {
    methods: ["POST"],
    operationIds: ["import_samples_api_v1_admin_dispatch_samples_import_post"],
  },
  "/api/v1/admin/dispatch/samples/{key}": {
    methods: ["PUT"],
    operationIds: ["update_sample_api_v1_admin_dispatch_samples__key__put"],
  },
  "/api/v1/admin/dispatch/samples/{key}/{action}": {
    methods: ["POST"],
    operationIds: ["review_api_v1_admin_dispatch_samples__key___action__post"],
  },
  "/api/v1/admin/dispatch/shadow/start": {
    methods: ["POST"],
    operationIds: ["start_shadow_api_v1_admin_dispatch_shadow_start_post"],
  },
  "/api/v1/admin/dispatch/shadow/stop": {
    methods: ["POST"],
    operationIds: ["stop_shadow_api_v1_admin_dispatch_shadow_stop_post"],
  },
  "/api/v1/admin/dispatch/train": {
    methods: ["POST"],
    operationIds: ["train_api_v1_admin_dispatch_train_post"],
  },
  "/api/v1/admin/effective/{user_id}": {
    methods: ["GET"],
    operationIds: ["effective_api_v1_admin_effective__user_id__get"],
  },
  "/api/v1/admin/effective/{user_id}/diagnosis": {
    methods: ["POST"],
    operationIds: ["diagnose_api_v1_admin_effective__user_id__diagnosis_post"],
  },
  "/api/v1/admin/effective/{user_id}/diagnosis-options": {
    methods: ["GET"],
    operationIds: [
      "diagnosis_options_api_v1_admin_effective__user_id__diagnosis_options_get",
    ],
  },
  "/api/v1/admin/enterprise-glossary": {
    methods: ["GET", "POST"],
    operationIds: [
      "listing_api_v1_admin_enterprise_glossary_get",
      "create_api_v1_admin_enterprise_glossary_post",
    ],
  },
  "/api/v1/admin/enterprise-glossary/sources/{aid}/{sid}/alignment": {
    methods: ["POST"],
    operationIds: [
      "alignment_api_v1_admin_enterprise_glossary_sources__aid___sid__alignment_post",
    ],
  },
  "/api/v1/admin/enterprise-glossary/sources/{aid}/{sid}/explain": {
    methods: ["POST"],
    operationIds: [
      "explain_api_v1_admin_enterprise_glossary_sources__aid___sid__explain_post",
    ],
  },
  "/api/v1/admin/enterprise-glossary/sources/{aid}/{sid}/suggest": {
    methods: ["POST"],
    operationIds: [
      "suggest_api_v1_admin_enterprise_glossary_sources__aid___sid__suggest_post",
    ],
  },
  "/api/v1/admin/enterprise-glossary/{key}": {
    methods: ["PUT"],
    operationIds: ["edit_api_v1_admin_enterprise_glossary__key__put"],
  },
  "/api/v1/admin/enterprise-glossary/{key}/state/{action}": {
    methods: ["POST"],
    operationIds: [
      "change_api_v1_admin_enterprise_glossary__key__state__action__post",
    ],
  },
  "/api/v1/admin/enterprise-glossary/{key}/versions/{version}": {
    methods: ["GET"],
    operationIds: [
      "reference_api_v1_admin_enterprise_glossary__key__versions__version__get",
    ],
  },
  "/api/v1/admin/operations/metrics": {
    methods: ["GET"],
    operationIds: ["operations_metrics_api_v1_admin_operations_metrics_get"],
  },
  "/api/v1/admin/organization-impact/{unit_id}": {
    methods: ["GET"],
    operationIds: [
      "organization_impact_api_v1_admin_organization_impact__unit_id__get",
    ],
  },
  "/api/v1/admin/organization/directory": {
    methods: ["GET"],
    operationIds: [
      "list_organization_directory_api_v1_admin_organization_directory_get",
    ],
  },
  "/api/v1/admin/organization/employee-departments": {
    methods: ["GET"],
    operationIds: [
      "employee_departments_api_v1_admin_organization_employee_departments_get",
    ],
  },
  "/api/v1/admin/organization/employees": {
    methods: ["GET", "POST"],
    operationIds: [
      "list_employees_api_v1_admin_organization_employees_get",
      "create_employee_api_v1_admin_organization_employees_post",
    ],
  },
  "/api/v1/admin/organization/employees/{employee_id}": {
    methods: ["DELETE", "GET", "PUT"],
    operationIds: [
      "remove_employee_api_v1_admin_organization_employees__employee_id__delete",
      "get_employee_api_v1_admin_organization_employees__employee_id__get",
      "update_employee_api_v1_admin_organization_employees__employee_id__put",
    ],
  },
  "/api/v1/admin/organization/fields/{kind}": {
    methods: ["GET"],
    operationIds: [
      "organization_fields_api_v1_admin_organization_fields__kind__get",
    ],
  },
  "/api/v1/admin/organization/import": {
    methods: ["POST"],
    operationIds: ["import_organization_api_v1_admin_organization_import_post"],
  },
  "/api/v1/admin/organization/records/{kind}": {
    methods: ["POST"],
    operationIds: [
      "create_organization_record_api_v1_admin_organization_records__kind__post",
    ],
  },
  "/api/v1/admin/organization/records/{kind}/{unit_id}": {
    methods: ["DELETE", "GET", "PATCH"],
    operationIds: [
      "delete_organization_record_api_v1_admin_organization_records__kind___unit_id__delete",
      "organization_record_api_v1_admin_organization_records__kind___unit_id__get",
      "update_organization_record_api_v1_admin_organization_records__kind___unit_id__patch",
    ],
  },
  "/api/v1/admin/organization/units": {
    methods: ["GET"],
    operationIds: [
      "list_organization_units_api_v1_admin_organization_units_get",
    ],
  },
  "/api/v1/admin/system/alert-webhook": {
    methods: ["PUT"],
    operationIds: [
      "update_alert_webhook_api_v1_admin_system_alert_webhook_put",
    ],
  },
  "/api/v1/admin/system/alert-webhook/test": {
    methods: ["POST"],
    operationIds: [
      "test_alert_webhook_api_v1_admin_system_alert_webhook_test_post",
    ],
  },
  "/api/v1/admin/system/closing-cache/clear": {
    methods: ["POST"],
    operationIds: [
      "clear_closing_cache_api_v1_admin_system_closing_cache_clear_post",
    ],
  },
  "/api/v1/admin/system/drift-scan": {
    methods: ["POST"],
    operationIds: ["drift_scan_api_v1_admin_system_drift_scan_post"],
  },
  "/api/v1/admin/system/drift-scan/{job_id}": {
    methods: ["GET"],
    operationIds: [
      "drift_scan_status_api_v1_admin_system_drift_scan__job_id__get",
    ],
  },
  "/api/v1/admin/system/drift-scan/{job_id}/retry-alert": {
    methods: ["POST"],
    operationIds: [
      "retry_drift_alert_api_v1_admin_system_drift_scan__job_id__retry_alert_post",
    ],
  },
  "/api/v1/admin/system/ops-health": {
    methods: ["GET"],
    operationIds: ["ops_health_api_v1_admin_system_ops_health_get"],
  },
  "/api/v1/admin/token-usage": {
    methods: ["GET"],
    operationIds: ["token_usage_api_v1_admin_token_usage_get"],
  },
  "/api/v1/admin/users": {
    methods: ["GET", "POST"],
    operationIds: [
      "list_users_api_v1_admin_users_get",
      "create_user_account_api_v1_admin_users_post",
    ],
  },
  "/api/v1/admin/users/{user_id}": {
    methods: ["DELETE", "PATCH"],
    operationIds: [
      "delete_user_account_api_v1_admin_users__user_id__delete",
      "update_user_account_api_v1_admin_users__user_id__patch",
    ],
  },
  "/api/v1/analysis/feedback/{key}": {
    methods: ["POST"],
    operationIds: ["feedback_api_v1_analysis_feedback__key__post"],
  },
  "/api/v1/auth/callback/{provider}": {
    methods: ["GET"],
    operationIds: ["oauth_callback_api_v1_auth_callback__provider__get"],
  },
  "/api/v1/auth/change-password": {
    methods: ["POST"],
    operationIds: ["change_password_api_v1_auth_change_password_post"],
  },
  "/api/v1/auth/initialize": {
    methods: ["POST"],
    operationIds: ["initialize_admin_api_v1_auth_initialize_post"],
  },
  "/api/v1/auth/login/local": {
    methods: ["POST"],
    operationIds: ["login_local_api_v1_auth_login_local_post"],
  },
  "/api/v1/auth/logout": {
    methods: ["POST"],
    operationIds: ["logout_api_v1_auth_logout_post"],
  },
  "/api/v1/auth/me": {
    methods: ["GET"],
    operationIds: ["get_me_api_v1_auth_me_get"],
  },
  "/api/v1/auth/oauth/{provider}": {
    methods: ["GET"],
    operationIds: ["oauth_login_api_v1_auth_oauth__provider__get"],
  },
  "/api/v1/auth/pats": {
    methods: ["GET", "POST"],
    operationIds: [
      "list_pats_api_v1_auth_pats_get",
      "create_pat_api_v1_auth_pats_post",
    ],
  },
  "/api/v1/auth/pats/{pat_id}": {
    methods: ["DELETE"],
    operationIds: ["revoke_pat_api_v1_auth_pats__pat_id__delete"],
  },
  "/api/v1/auth/preferences": {
    methods: ["GET", "PATCH"],
    operationIds: [
      "get_preferences_api_v1_auth_preferences_get",
      "patch_preferences_api_v1_auth_preferences_patch",
    ],
  },
  "/api/v1/auth/preferences/runtime": {
    methods: ["GET", "PATCH"],
    operationIds: [
      "get_runtime_preferences_api_v1_auth_preferences_runtime_get",
      "patch_runtime_preferences_api_v1_auth_preferences_runtime_patch",
    ],
  },
  "/api/v1/auth/providers": {
    methods: ["GET"],
    operationIds: ["list_auth_providers_api_v1_auth_providers_get"],
  },
  "/api/v1/auth/register": {
    methods: ["POST"],
    operationIds: ["register_api_v1_auth_register_post"],
  },
  "/api/v1/auth/setup-status": {
    methods: ["GET"],
    operationIds: ["setup_status_api_v1_auth_setup_status_get"],
  },
  "/api/v1/skill-studio": {
    methods: ["GET"],
    operationIds: ["applications_for_user_api_v1_skill_studio_get"],
  },
  "/api/v1/skill-studio/compare": {
    methods: ["POST"],
    operationIds: ["compare_api_v1_skill_studio_compare_post"],
  },
  "/api/v1/skill-studio/compare/options": {
    methods: ["GET"],
    operationIds: ["compare_options_api_v1_skill_studio_compare_options_get"],
  },
  "/api/v1/skill-studio/compare/proposal": {
    methods: ["POST"],
    operationIds: ["propose_joint_api_v1_skill_studio_compare_proposal_post"],
  },
  "/api/v1/skill-studio/conditions": {
    methods: ["POST"],
    operationIds: ["initial_conditions_api_v1_skill_studio_conditions_post"],
  },
  "/api/v1/skill-studio/follow-up": {
    methods: ["POST"],
    operationIds: ["follow_up_api_v1_skill_studio_follow_up_post"],
  },
  "/api/v1/skill-studio/handoff": {
    methods: ["POST"],
    operationIds: ["preview_handoff_api_v1_skill_studio_handoff_post"],
  },
  "/api/v1/skill-studio/handoff/execute": {
    methods: ["POST"],
    operationIds: ["execute_handoff_api_v1_skill_studio_handoff_execute_post"],
  },
  "/api/v1/skill-studio/route-options": {
    methods: ["POST"],
    operationIds: ["route_options_api_v1_skill_studio_route_options_post"],
  },
  "/api/v1/skill-studio/{app}": {
    methods: ["GET"],
    operationIds: ["workspace_api_v1_skill_studio__app__get"],
  },
  "/api/v1/skill-studio/{app}/assets": {
    methods: ["POST"],
    operationIds: ["add_asset_api_v1_skill_studio__app__assets_post"],
  },
  "/api/v1/skill-studio/{app}/assets/sync": {
    methods: ["POST"],
    operationIds: ["sync_assets_api_v1_skill_studio__app__assets_sync_post"],
  },
  "/api/v1/skill-studio/{app}/assets/{key}/{version}": {
    methods: ["POST"],
    operationIds: [
      "change_asset_api_v1_skill_studio__app__assets__key___version__post",
    ],
  },
  "/api/v1/skill-studio/{app}/availability": {
    methods: ["POST"],
    operationIds: [
      "check_availability_api_v1_skill_studio__app__availability_post",
    ],
  },
  "/api/v1/skill-studio/{app}/documents": {
    methods: ["POST"],
    operationIds: ["update_document_api_v1_skill_studio__app__documents_post"],
  },
  "/api/v1/skill-studio/{app}/drafts": {
    methods: ["POST"],
    operationIds: ["save_api_v1_skill_studio__app__drafts_post"],
  },
  "/api/v1/skill-studio/{app}/drafts/{key}/submit": {
    methods: ["POST"],
    operationIds: ["submit_api_v1_skill_studio__app__drafts__key__submit_post"],
  },
  "/api/v1/skill-studio/{app}/drafts/{key}/{revision}": {
    methods: ["GET"],
    operationIds: [
      "version_api_v1_skill_studio__app__drafts__key___revision__get",
    ],
  },
  "/api/v1/skill-studio/{app}/drafts/{key}/{revision}/download": {
    methods: ["POST"],
    operationIds: [
      "export_draft_api_v1_skill_studio__app__drafts__key___revision__download_post",
    ],
  },
  "/api/v1/skill-studio/{app}/drafts/{key}/{revision}/test": {
    methods: ["POST"],
    operationIds: [
      "preview_api_v1_skill_studio__app__drafts__key___revision__test_post",
    ],
  },
  "/api/v1/skill-studio/{app}/insights": {
    methods: ["GET"],
    operationIds: ["skill_insights_api_v1_skill_studio__app__insights_get"],
  },
  "/api/v1/skill-studio/{app}/interview": {
    methods: ["POST"],
    operationIds: ["interview_api_v1_skill_studio__app__interview_post"],
  },
  "/api/v1/skill-studio/{app}/published/{agent}/{key}/download": {
    methods: ["POST"],
    operationIds: [
      "export_live_api_v1_skill_studio__app__published__agent___key__download_post",
    ],
  },
  "/api/v1/skill-studio/{app}/published/{agent}/{key}/execute": {
    methods: ["POST"],
    operationIds: [
      "run_api_v1_skill_studio__app__published__agent___key__execute_post",
    ],
  },
  "/api/v1/skill-studio/{app}/registry": {
    methods: ["GET"],
    operationIds: ["registry_api_v1_skill_studio__app__registry_get"],
  },
  "/api/v1/skill-studio/{app}/reviews/{ticket}": {
    methods: ["POST"],
    operationIds: ["decide_api_v1_skill_studio__app__reviews__ticket__post"],
  },
  "/api/v1/skill-studio/{app}/roles": {
    methods: ["GET"],
    operationIds: ["studio_roles_api_v1_skill_studio__app__roles_get"],
  },
  "/api/v1/skill-studio/{app}/roles/{role}": {
    methods: ["POST"],
    operationIds: ["change_role_api_v1_skill_studio__app__roles__role__post"],
  },
  "/health": { methods: ["GET"], operationIds: ["health_check_health_get"] },
  "/health/ready": {
    methods: ["GET"],
    operationIds: ["readiness_check_health_ready_get"],
  },
} as const satisfies Record<string, GatewayRouteOperation>;

export type GatewayApiPath = keyof typeof GATEWAY_OPENAPI_PATHS;
