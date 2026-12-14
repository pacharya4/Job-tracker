# Step-by-Step Google Cloud OAuth 2.0 Setup Guide

To allow the Job Application Tracker to read your job application emails, you need an authorized OAuth 2.0 credential from Google Cloud Console.

> [!IMPORTANT]
> The app requests **strictly read-only** access (`https://www.googleapis.com/auth/gmail.readonly`).
> It can **never** send, delete, edit, or archive your emails.

---

## 1. Create a Google Cloud Project

1. Go to the [Google Cloud Console](https://console.cloud.google.com/).
2. Log in with your personal Gmail account.
3. Click the project dropdown in the top-left and click **New Project**.
4. Name the project `Job Application Tracker` (or any name you prefer) and click **Create**.
5. Make sure the new project is selected in the top dropdown.

---

## 2. Enable the Gmail API

1. In the search bar at the top, search for `Gmail API`.
2. Click **Gmail API** in the marketplace results.
3. Click the blue **Enable** button.

---

## 3. Configure the OAuth Consent Screen

1. In the left navigation menu, go to **APIs & Services** > **OAuth consent screen**.
2. Select **External** user type and click **Create**.
3. Fill in the required fields:
   - **App name**: `Job Tracker`
   - **User support email**: Select your Gmail address
   - **Developer contact information**: Enter your Gmail address
4. Click **Save and Continue**.
5. On the **Scopes** page, click **Add or Remove Scopes**:
   - Filter or look for: `.../auth/gmail.readonly` (Read, compose, send, and permanently delete all your email from Gmail — select ONLY the row that says **Read resources from Gmail**)
   - Check the box for `https://www.googleapis.com/auth/gmail.readonly`.
   - Click **Update**, then **Save and Continue**.
6. On the **Test users** page:
   - Click **+ Add Users**.
   - Enter your Gmail address.
   - Click **Add**, then **Save and Continue**.
7. Click **Back to Dashboard**.

---

## 4. Create Desktop OAuth Credentials

1. In the left menu, go to **APIs & Services** > **Credentials**.
2. Click **+ Create Credentials** at the top and select **OAuth client ID**.
3. In the **Application type** dropdown, select **Desktop app**.
4. In the **Name** field, enter `Job Tracker Desktop`.
5. Click **Create**.
6. A dialog will appear with "OAuth client created". Click **Download JSON**.
7. Rename the downloaded file to `credentials.json` and move it to your project directory:
   ```bash
   mv ~/Downloads/client_secret_*.json /Users/prasiddha_10/Documents/project/job-tracker/credentials.json
   ```

---

## 5. Verify Your Configuration

1. In `/Users/prasiddha_10/Documents/project/job-tracker/.env`:
   Make sure you have:
   ```env
   GOOGLE_OAUTH_CREDENTIALS_PATH=credentials.json
   GOOGLE_OAUTH_TOKEN_PATH=token.json
   MY_EMAIL=your-email@gmail.com
   ```
2. Verify that `credentials.json` is in `.gitignore` (it already is).

---

## 6. Run First-Time Authentication & Backfill

Run:
```bash
cd /Users/prasiddha_10/Documents/project/job-tracker
source .venv/bin/activate
python scripts/run_sync.py --backfill
```

What happens on first run:
- A browser window opens prompting you to log into your Google account.
- Google may show an "unverified app" screen (standard for development apps). Click **Advanced** > **Go to Job Tracker (unsafe)**.
- Confirm the read-only Gmail permission.
- The browser will show "The authentication flow has completed".
- A `token.json` file is saved locally in your repository for automatic future refreshes.
- The 90-day backfill runs immediately!
