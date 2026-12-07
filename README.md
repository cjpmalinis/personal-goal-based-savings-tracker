# Personal Goal-Based Savings Tracker

A Flask web application with the updated green-and-white frontend from the latest group project ZIP. It uses SQLite for local development and Neon/PostgreSQL when `DATABASE_URL` is configured.

## Features
- First name, last name, username registration
- Password hashing and login
- Security-question password recovery
- Account profile and password settings
- Multiple savings goals
- Goal-specific deposits and withdrawals
- Prevents withdrawing more than the selected goal's balance
- Per-goal progress and overall savings total
- Transaction history, edit and delete
- SQLite locally; PostgreSQL on Render

## Local setup
```bash
python -m pip install -r requirements.txt
python Python/app.py
```
Open `http://127.0.0.1:5001`.

## Render + Neon deployment
1. Create a Neon PostgreSQL project.
2. Copy its PostgreSQL connection string.
3. Push the project files to the GitHub repository root.
4. In Render, create/sync the Blueprint from `render.yaml`.
5. Set `DATABASE_URL` to the Neon connection string. Keep the generated `SECRET_KEY`.
6. Deploy.

## Important
- Do not commit `.env`, database files, passwords, or database connection strings.
- The deployed database starts empty. Data in any local SQLite file is not automatically imported.
- Existing PostgreSQL data will be preserved by the schema's `CREATE TABLE IF NOT EXISTS` and `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` migrations.
- Existing transactions without a `goal_id` remain visible as Unassigned in History and are not included in an individual goal's balance. Assign them to a goal by editing them.
- Security-question recovery depends on the user remembering their answer. Answers are hashed before storage.
- This is a classroom project, not a production financial service. Do not store bank credentials or card details.
- Render free services may sleep after inactivity. Neon free plan has usage limits; keep independent backups of important records.
