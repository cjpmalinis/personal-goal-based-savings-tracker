# Savings Tracker — Fresh Start Deployment

This package is based on the latest PostgreSQL/Render-ready Savings Tracker project.

## IMPORTANT: one-time Neon database reset

The first time this version starts against the configured Neon PostgreSQL database, it runs a one-time migration that permanently clears:
- all users
- all bank/digital/cash accounts
- all savings goals
- all transactions

It then records the migration key `2026-12-08-reset-all-user-data` in `app_migrations`. Later restarts and deployments will NOT repeat the reset. Newly registered users and their data will be retained.

**This is destructive.** It is intended only because the project owner explicitly requested a complete fresh start. Back up the Neon database first if any old records may still be needed.

## Deploy

1. Extract this ZIP.
2. Upload/replace the project contents at the root of the existing GitHub repository.
3. Do not upload any local `.db` files or secrets.
4. Commit to `main`; Render should deploy automatically.
5. Keep the existing Render `DATABASE_URL` and `SECRET_KEY` environment variables unchanged.
6. After Render reports Live, test signup and login.

## Important

- The one-time reset runs only when `DATABASE_URL` points to the Neon PostgreSQL database.
- It does not delete the PostgreSQL schema or migration history.
- Do not remove the `app_migrations` table or the migration key; doing so would allow the reset to run again.
- The Python syntax is checked, but the live deployment must still be tested.
- Free hosting/database plans have limits. Keep backups of important data.
