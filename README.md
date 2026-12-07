# Personal Goal-Based Savings Tracker

A Flask + SQLite web application for managing personal savings goals.

## Features

- User registration and login
- Password hashing
- Create, edit, and delete savings goals
- Goal-specific deposits and withdrawals
- Prevent withdrawals greater than the selected goal's balance
- Transaction history and management
- Overall savings progress
- Change password
- Administrator-assisted password reset workflow

## Local setup (Windows)

1. Install Python 3.10 or later.
2. Open a terminal in the project folder.
3. Install dependencies:

   ```powershell
   python -m pip install -r requirements.txt
   ```

4. Run the app:

   ```powershell
   python Python/app.py
   ```

5. Open http://127.0.0.1:5001

## Deploy to Render

This repository includes `render.yaml` for a Render Web Service.

1. Push this project to a **public GitHub repository**.
2. Sign in to Render and choose **New + > Blueprint**.
3. Connect the GitHub repository and deploy the Blueprint.
4. Render will create a paid Starter web service and attach a 1 GB persistent disk.
5. Wait for deployment to finish, then open the `onrender.com` URL shown in Render.

The Blueprint generates a random `SECRET_KEY` and stores the SQLite database at `/var/data/savings.db` on the persistent disk.

### Important hosting and data notes

- This app uses SQLite. The attached persistent disk is required to preserve user accounts and savings records across restarts and deployments.
- Render persistent disks require a paid web service. The free web-service filesystem is ephemeral; SQLite data stored there can be lost after restart or redeploy.
- The SQLite database is intentionally excluded from Git using `.gitignore`. Do not upload real user records or credentials to a public repository.
- The deployed database starts empty. Existing local `savings.db` records are not automatically transferred.
- This project is a classroom prototype, not a production financial service. Do not store bank credentials, card details, or sensitive financial information.
- Forgot Password is administrator-assisted: a reset link is printed in the service logs. The app does not send reset emails. Verify the requester's identity before sharing a link.
- Use one web-service instance. SQLite on a single persistent disk is not configured for multiple app instances.
- Before inviting users, test registration, login, goal creation, deposits, withdrawals, edits, deletion, and password reset on the live URL.

## Project structure

```text
Personal_Goal_Based_Savings_Tracker_Final/
├── Python/
│   └── app.py
├── Web/
│   ├── CSS/
│   └── HTML templates
├── requirements.txt
├── render.yaml
├── .gitignore
└── README.md
```
