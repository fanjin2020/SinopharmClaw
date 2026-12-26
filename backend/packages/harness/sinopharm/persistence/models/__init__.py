"""ORM model registration entry point.

Importing this module ensures all ORM models are registered with
``Base.metadata`` so Alembic autogenerate detects every table.

The actual ORM classes have moved to entity-specific subpackages:
- ``sinopharm.persistence.thread_meta``
- ``sinopharm.persistence.run``
- ``sinopharm.persistence.feedback``
- ``sinopharm.persistence.user``

``RunEventRow`` remains in ``sinopharm.persistence.models.run_event`` because
its storage implementation lives in ``sinopharm.runtime.events.store.db`` and
there is no matching entity directory.
"""

from sinopharm.persistence.agents.access_model import agent_account_grants
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.applications import TABLES as application_tables
from sinopharm.persistence.channel_connections.model import (
    ChannelConnectionRow,
    ChannelConversationRow,
    ChannelCredentialRow,
    ChannelOAuthStateRow,
)
from sinopharm.persistence.channel_leases.model import ChannelLeaseRow
from sinopharm.persistence.channel_runtime_configs.model import ChannelRuntimeConfigRow
from sinopharm.persistence.channel_thread_bindings.model import ChannelThreadBindingRow
from sinopharm.persistence.channel_webhook_inbox import inbox as channel_webhook_inbox  # noqa: F401
from sinopharm.persistence.closing import TABLES as closing_tables
from sinopharm.persistence.evolution import TABLES as evolution_tables
from sinopharm.persistence.extension_leases.model import ExtensionExecutionLeaseRow
from sinopharm.persistence.feedback.model import FeedbackRow
from sinopharm.persistence.governance import TABLES as governance_tables
from sinopharm.persistence.intelligence import TABLES as intelligence_tables
from sinopharm.persistence.intelligence_router import TABLES as dispatch_tables
from sinopharm.persistence.login_throttle.model import LoginThrottleRow
from sinopharm.persistence.managed_subagents.model import ManagedSubagentRow
from sinopharm.persistence.mcp_oauth_tokens.model import McpOAuthTokenRow
from sinopharm.persistence.mcp_tasks.model import McpTaskRow
from sinopharm.persistence.models.run_event import RunEventRow, RunEventThreadSeqRow
from sinopharm.persistence.notification_deliveries.model import NotificationDeliveryRow
from sinopharm.persistence.ops_delivery import outbox as ops_outbox_table
from sinopharm.persistence.ops_delivery import settings as ops_settings_table
from sinopharm.persistence.ops_jobs import jobs as ops_jobs_table
from sinopharm.persistence.organization.access import organization_user_grants
from sinopharm.persistence.organization.administration import system_policy, usage
from sinopharm.persistence.organization.business import business_roles, employee_accounts, user_business_roles
from sinopharm.persistence.organization.database_sources import hr_database_sources, hr_system_database_sources
from sinopharm.persistence.organization.details import company_details, department_details
from sinopharm.persistence.organization.employees import employees
from sinopharm.persistence.organization.model import OrganizationUnitRow
from sinopharm.persistence.organization.payroll import payroll_records
from sinopharm.persistence.organization.personnel import personnel_records
from sinopharm.persistence.organization.role_scope import role_apps, role_resources
from sinopharm.persistence.personal_access_tokens.model import PersonalAccessTokenRow
from sinopharm.persistence.projects.model import ProjectDocumentRow, ProjectRow
from sinopharm.persistence.run.model import RunChangeClockRow, RunRow
from sinopharm.persistence.scheduled_task_events.model import ScheduledTaskEventRow
from sinopharm.persistence.scheduled_task_runs.model import ScheduledTaskRunRow
from sinopharm.persistence.scheduled_tasks.model import ScheduledTaskRow
from sinopharm.persistence.skill_mutations.model import SkillAssetRow, SkillOperationRow, SkillOwnerRow, SkillProposalRow
from sinopharm.persistence.subagent_batches.model import SubagentBatchItemRow, SubagentBatchRow
from sinopharm.persistence.thread_meta.model import ThreadMetaRow
from sinopharm.persistence.thread_reads.model import ThreadReadMarkerRow, ThreadReadVersionRow
from sinopharm.persistence.user.im_notifications import ImNotificationPreferenceRow
from sinopharm.persistence.user.model import UserPreferenceRow, UserRow
from sinopharm.persistence.webhook_delivery.model import WebhookDeliveryRow

__all__ = [
    "ExtensionExecutionLeaseRow",
    "AgentRow",
    "agent_account_grants",
    "application_tables",
    "closing_tables",
    "evolution_tables",
    "ops_jobs_table",
    "ops_outbox_table",
    "ops_settings_table",
    "governance_tables",
    "intelligence_tables",
    "dispatch_tables",
    "role_apps",
    "role_resources",
    "ChannelConnectionRow",
    "ChannelConversationRow",
    "ChannelCredentialRow",
    "ChannelLeaseRow",
    "ChannelOAuthStateRow",
    "ChannelRuntimeConfigRow",
    "ChannelThreadBindingRow",
    "FeedbackRow",
    "LoginThrottleRow",
    "McpOAuthTokenRow",
    "McpTaskRow",
    "ManagedSubagentRow",
    "NotificationDeliveryRow",
    "OrganizationUnitRow",
    "organization_user_grants",
    "system_policy",
    "usage",
    "hr_database_sources",
    "hr_system_database_sources",
    "company_details",
    "department_details",
    "employees",
    "personnel_records",
    "business_roles",
    "employee_accounts",
    "user_business_roles",
    "payroll_records",
    "PersonalAccessTokenRow",
    "ProjectDocumentRow",
    "ProjectRow",
    "RunEventRow",
    "RunEventThreadSeqRow",
    "RunChangeClockRow",
    "RunRow",
    "SkillAssetRow",
    "SkillOperationRow",
    "SkillOwnerRow",
    "SkillProposalRow",
    "ScheduledTaskEventRow",
    "ScheduledTaskRow",
    "ScheduledTaskRunRow",
    "SubagentBatchRow",
    "SubagentBatchItemRow",
    "ThreadMetaRow",
    "ThreadReadMarkerRow",
    "ThreadReadVersionRow",
    "UserPreferenceRow",
    "ImNotificationPreferenceRow",
    "UserRow",
    "WebhookDeliveryRow",
]
