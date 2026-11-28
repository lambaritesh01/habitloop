from alembic import context
from habitloop_common.migrations import run_alembic_env

run_alembic_env(context, schema="recommendation")
