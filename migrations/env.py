from alembic import context

from sanjuro import config as app_config
from sanjuro.db import make_engine
from sanjuro.models import Base

target_metadata = Base.metadata


def run(connection):
    context.configure(
        connection=connection, target_metadata=target_metadata, render_as_batch=True,
        # The core's, or a plugin's own (`sanjuro.migrate.version_table`).
        version_table=context.config.attributes.get("version_table", "alembic_version"),
    )  # fmt: skip
    with context.begin_transaction():
        context.run_migrations()


connection = context.config.attributes.get("connection")
if connection is not None:
    run(connection)
else:
    # Plain `alembic` command line: use the database named by the environment.
    engine = make_engine(app_config.database_url(app_config.from_env()["DATA_DIR"]))
    # Use `bin/dev migrate` (`sanjuro.migrate`) instead: it turns foreign keys off for the migrations that need it.
    with engine.connect() as conn:
        run(conn)
        conn.commit()
