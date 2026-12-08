# Personal Goal-Based Savings Tracker

This is the latest SavingsTracker project with the updated green-and-white frontend, bank/digital-bank/cash accounts, savings goals, categories, analytics, milestones, account settings, and security-question password recovery.

## Database
- Local development: SQLite (`Python/savings.db`)
- Hosted deployment: Neon PostgreSQL using the `DATABASE_URL` environment variable.
- The application creates and updates the PostgreSQL schema at startup.

## Local development
```bash
python -m pip install -r requirements.txt
python Python/app.py
```
Open http://127.0.0.1:5001.

## Render + Neon deployment
1. Push the files in this repository to GitHub, with `render.yaml` at the repository root.
2. In Render, sync the Blueprint.
3. Set `DATABASE_URL` to the Neon PostgreSQL connection string.
4. Keep the generated `SECRET_KEY` environment variable.
5. Deploy with the Render Blueprint.

## Important data notes
- Do not commit `Python/savings.db`, `.env`, database passwords, or connection strings to GitHub.
- The SQLite database included in a developer's local copy is not automatically imported into Neon.
- Existing PostgreSQL users from the previous username-based application are preserved in the database. During migration, legacy usernames are mapped to addresses ending in `@legacy.local`; those users may need to use the mapped address or arrange a profile update after signing in.
- Existing savings goals and transaction history are retained. Old transactions are assigned to a Cash account during migration when they did not have an account.
- The app's active purchase goals are compared against the user's total available savings. When a goal is marked achieved, the user selects the account(s) that pay for it; the payment is recorded as an expense and can be undone from Achieved Goals.
- This is a classroom project, not a production banking application. Do not store bank login credentials, card numbers, or other highly sensitive financial information.
- Render's free web service can sleep after inactivity. Neon free tier has usage limits. Keep separate backups of important data.
