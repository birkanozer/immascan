# shortcut: no alembic.ini or script.py.mako, so migrations are written by hand and the
# `alembic revision` CLI does not work; upgrade when the first milestone-1 migration is added
# (add both files and let this env.py fall back to a URL when no connection is passed).
from alembic import context

# db.migrate() hands in the app's engine connection (WAL pragmas already applied).
context.configure(connection=context.config.attributes["connection"], render_as_batch=True)
with context.begin_transaction():
    context.run_migrations()
