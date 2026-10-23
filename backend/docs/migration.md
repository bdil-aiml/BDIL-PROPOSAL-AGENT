# Separate migration requirements

Original repositories remain authoritative for their existing accounts, session configuration,
SQLite databases, usage/cost/audit histories, jobs, human reviews, artifacts, checkpoints,
runtime plans and approved historical packages. None of those mutable runtime states are migrated.
Original default databases remain under each original repository's output/application/app.db;
environment overrides may point elsewhere and must be inventoried by the operator before migration.
Do not reprice historical ledger rows or activate DRAFT successors during migration.
The target creates its own database and storage under its own output directory.
No API keys, workspace identifiers, .env files, existing virtual environments, logs or caches were copied.
Optional RAG requires separate corpus/index configuration. Word/LibreOffice rendering requires
its own installed toolchain and is not proven by offline structural checks.
