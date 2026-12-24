"""ORM model registration entry point.

Importing this module ensures all ORM models are registered with
``Base.metadata`` so Alembic autogenerate detects every table.

The actual ORM classes have moved to entity-specific subpackages:
- ``deerflow.persistence.thread_meta``
- ``deerflow.persistence.run``
- ``deerflow.persistence.feedback``
- ``deerflow.persistence.user``

``RunEventRow`` remains in ``deerflow.persistence.models.run_event`` because
its storage implementation lives in ``deerflow.runtime.events.store.db`` and
there is no matching entity directory.
"""

from deerflow.persistence.agents.access_model import agent_account_grants
from deerflow.persistence.agents.model import AgentRow
from deerflow.persistence.applications import TABLES as application_tables
from deerflow.persistence.channel_connections.model import (
    ChannelConnectionRow,
    ChannelConversationRow,
    ChannelCredentialRow,
    ChannelOAuthStateRow,
)
from deerflow.persistence.channel_leases.model import ChannelLeaseRow
from deerflow.persistence.channel_runtime_configs.model import ChannelRuntimeConfigRow
from deerflow.persistence.channel_thread_bindings.model import ChannelThreadBindingRow
from deerflow.persistence.closing import TABLES as closing_tables
from deerflow.persistence.evolution import TABLES as evolution_tables
from deerflow.persistence.extension_leases.model import ExtensionExecutionLeaseRow
from deerflow.persistence.feedback.model import FeedbackRow
from deerflow.persistence.governance import TABLES as governance_tables
from deerflow.persistence.intelligence import TABLES as intelligence_tables
from deerflow.persistence.intelligence_router import TABLES as dispatch_tables
from deerflow.persistence.login_throttle.model import LoginThrottleRow
from deerflow.persistence.managed_subagents.model import ManagedSubagentRow
from deerflow.persistence.mcp_oauth_tokens.model import McpOAuthTokenRow
from deerflow.persistence.mcp_tasks.model import McpTaskRow
from deerflow.persistence.models.run_event import RunEventRow, RunEventThreadSeqRow
from deerflow.persistence.notification_deliveries.model import NotificationDeliveryRow
from deerflow.persistence.ops_delivery import outbox as ops_outbox_table
from deerflow.persistence.ops_delivery import settings as ops_settings_table
from deerflow.persistence.ops_jobs import jobs as ops_jobs_table
from deerflow.persistence.organization.access import organization_user_grants
from deerflow.persistence.organization.administration import system_policy, usage
from deerflow.persistence.organization.business import business_roles, employee_accounts, user_business_roles
from deerflow.persistence.organization.database_sources import hr_database_sources, hr_system_database_sources
from deerflow.persistence.organization.details import company_details, department_details
from deerflow.persistence.organization.employees import employees
from deerflow.persistence.organization.model import OrganizationUnitRow
from deerflow.persistence.organization.payroll import payroll_records
from deerflow.persistence.organization.personnel import personnel_records
from deerflow.persistence.organization.role_scope import role_apps, role_resources
from deerflow.persistence.personal_access_tokens.model import PersonalAccessTokenRow
from deerflow.persistence.projects.model import ProjectDocumentRow, ProjectRow
from deerflow.persistence.run.model import RunChangeClockRow, RunRow
from deerflow.persistence.scheduled_task_events.model import ScheduledTaskEventRow
from deerflow.persistence.scheduled_task_runs.model import ScheduledTaskRunRow
from deerflow.persistence.scheduled_tasks.model import ScheduledTaskRow
from deerflow.persistence.skill_mutations.model import SkillAssetRow, SkillOperationRow, SkillOwnerRow, SkillProposalRow
from deerflow.persistence.subagent_batches.model import SubagentBatchItemRow, SubagentBatchRow
from deerflow.persistence.thread_meta.model import ThreadMetaRow
from deerflow.persistence.thread_reads.model import ThreadReadMarkerRow, ThreadReadVersionRow
from deerflow.persistence.user.im_notifications import ImNotificationPreferenceRow
from deerflow.persistence.user.model import UserPreferenceRow, UserRow
from deerflow.persistence.webhook_delivery.model import WebhookDeliveryRow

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
