"""Reusable backend-agnostic contract test suites for Karu drivers."""

from karu.testing.contracts.ai import contract_conversation_store
from karu.testing.contracts.app_structure import contract_app_structure
from karu.testing.contracts.audit import contract_audit_store
from karu.testing.contracts.auth import contract_users_provider
from karu.testing.contracts.broadcast import contract_broadcast_driver
from karu.testing.contracts.broadcast_cluster import (
    contract_broadcast_history,
    contract_broadcast_presence,
)
from karu.testing.contracts.cache import contract_cache_lock, contract_cache_store
from karu.testing.contracts.db_core import (
    contract_json_decimal_and_listeners,
    contract_replicas_and_sticky,
    contract_transactions_and_savepoints,
)
from karu.testing.contracts.db_query import contract_crud_and_query_builder
from karu.testing.contracts.db_schema import (
    contract_postgres_concurrent_index,
    contract_schema_and_migrations,
)
from karu.testing.contracts.db_session import contract_db_session_replicas, contract_db_sessions
from karu.testing.contracts.feature import contract_feature_store
from karu.testing.contracts.hash import contract_hasher
from karu.testing.contracts.mail import contract_mail_transport
from karu.testing.contracts.notification import contract_notification_channel
from karu.testing.contracts.orm import contract_orm_models
from karu.testing.contracts.package import contract_package
from karu.testing.contracts.queue import contract_lapsed_jobs, contract_queue_driver
from karu.testing.contracts.queue_batches import contract_batch_repository
from karu.testing.contracts.rate import contract_atomic_window_counter
from karu.testing.contracts.search import contract_search_engine
from karu.testing.contracts.session import contract_session_store
from karu.testing.contracts.settings import contract_settings_store
from karu.testing.contracts.storage import contract_disk_operations
from karu.testing.contracts.tenants import contract_tenant_owned
from karu.testing.contracts.two_node import (
    contract_cross_node_queue,
    contract_cross_node_schedule,
    contract_cross_node_sessions,
    contract_cross_node_settings,
    contract_cross_node_shared_state,
)
from karu.testing.contracts.workflow import contract_workflow_store

__all__ = [
    "contract_app_structure",
    "contract_atomic_window_counter",
    "contract_audit_store",
    "contract_batch_repository",
    "contract_broadcast_driver",
    "contract_broadcast_history",
    "contract_broadcast_presence",
    "contract_cache_lock",
    "contract_cache_store",
    "contract_conversation_store",
    "contract_cross_node_queue",
    "contract_cross_node_schedule",
    "contract_cross_node_sessions",
    "contract_cross_node_settings",
    "contract_cross_node_shared_state",
    "contract_crud_and_query_builder",
    "contract_db_session_replicas",
    "contract_db_sessions",
    "contract_disk_operations",
    "contract_feature_store",
    "contract_hasher",
    "contract_json_decimal_and_listeners",
    "contract_lapsed_jobs",
    "contract_mail_transport",
    "contract_notification_channel",
    "contract_orm_models",
    "contract_package",
    "contract_postgres_concurrent_index",
    "contract_queue_driver",
    "contract_replicas_and_sticky",
    "contract_schema_and_migrations",
    "contract_search_engine",
    "contract_session_store",
    "contract_settings_store",
    "contract_tenant_owned",
    "contract_transactions_and_savepoints",
    "contract_users_provider",
    "contract_workflow_store",
]
