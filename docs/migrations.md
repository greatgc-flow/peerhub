# CoreStore schema migrations

CoreStore upgrades older databases in place. It refuses a database written by a
newer schema version with `SchemaVersionError` (exit code 6).
[`SUPPORTED_SCHEMA_VERSION`](../peerhub/core/schema_version.py) defines the
supported schema.

Use the [upgrade and restore procedure](windows.md#upgrade) to back up and check
your store. To test a newer build against existing data, use an explicit
[`--db`](config-hierarchy.md#store) pointing at a copy.

The [legacy v0 workflow](history/legacy-v0-migrations.md) records the Alembic experiment.
