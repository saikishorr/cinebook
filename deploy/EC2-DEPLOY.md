# Deploying CineBook to one AWS EC2 server

Everything (Postgres, the API and the website) runs on a single Ubuntu server.

## Part A: in the AWS Console (you)

1. Go to **EC2 → Launch instance**.
   - AMI: **Ubuntu Server 24.04 LTS**
   - Type: **t3.small** (t3.micro works, but slowly)
   - Key pair: create one, download the `.pem` file, and keep it safe
   - Storage: 20 GB
2. **Security group** inbound rules:
   - SSH (22): **My IP** only
   - HTTP (80): Anywhere
   - HTTPS (443): Anywhere
   - Do **not** open 8000 or 5432.
3. Launch the instance, then go to **Elastic IPs → Allocate** and associate the address with the instance, so the IP doesn't change after a restart.

## Part B: connect (from Windows PowerShell)

```powershell
ssh -i C:\path\to\key.pem ubuntu@<ELASTIC-IP>
```

## Part C: on the server

```bash
# 1. Install the software
sudo apt update && sudo apt install -y python3-venv python3-pip postgresql nginx git
curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash - && sudo apt install -y nodejs

# 2. Get the code (push your repo to GitHub first, or copy it with scp)
sudo mkdir -p /opt/cinebook && sudo chown ubuntu /opt/cinebook
git clone <YOUR-REPO-URL> /opt/cinebook
cd /opt/cinebook

# 3. Database. Pick a strong password.
sudo -u postgres psql -c "CREATE USER cinebook WITH PASSWORD 'CHANGE_ME';"
sudo -u postgres psql -c "CREATE DATABASE moviebooking OWNER cinebook;"
psql "postgresql://cinebook:CHANGE_ME@localhost/moviebooking" -f db/schema.sql
psql "postgresql://cinebook:CHANGE_ME@localhost/moviebooking" -f db/seed.sql

# 4. Backend
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt
cp backend/.env.example backend/.env
nano backend/.env          # edit it as described below

# 5. Add the show schedule
.venv/bin/python scripts/schedule_shows.py

# 6. Frontend
cd frontend && npm ci && VITE_API_URL=/api npm run build && cd ..

# 7. Run the API as a service
sudo cp deploy/cinebook.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now cinebook
sudo systemctl status cinebook        # should say "active (running)"

# 8. nginx
sudo cp deploy/nginx-cinebook.conf /etc/nginx/sites-available/cinebook
sudo ln -sf /etc/nginx/sites-available/cinebook /etc/nginx/sites-enabled/cinebook
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl reload nginx
```

Then open `http://<ELASTIC-IP>` in your browser.

### Values to set in `backend/.env` on the server

```
DATABASE_URL=postgresql://cinebook:CHANGE_ME@localhost:5432/moviebooking
API_PREFIX=/api
CORS_ORIGINS=http://<ELASTIC-IP>
PUBLIC_SITE_URL=http://<ELASTIC-IP>
HOLDS_BACKEND=postgres
QUEUE_BACKEND=inline
EMAIL_BACKEND=log
```

Keep your other keys (the chat API key, `DEMO_PHONE_ACCESS_CODE`) and give them new values. Don't reuse your local passwords.

## Keeping showtimes available

Shows only exist as far ahead as the last time the scheduler ran. Add a cron job to run it every night:

```bash
crontab -e
# add this line:
0 3 * * * cd /opt/cinebook && .venv/bin/python scripts/schedule_shows.py >> /var/log/cinebook-schedule.log 2>&1
```

(Create the log file first: `sudo touch /var/log/cinebook-schedule.log && sudo chown ubuntu /var/log/cinebook-schedule.log`.)

## Updating the site later

```bash
cd /opt/cinebook && git pull
.venv/bin/pip install -r backend/requirements.txt
(cd frontend && npm ci && VITE_API_URL=/api npm run build)
sudo systemctl restart cinebook
```

## When something doesn't work

- API logs: `sudo journalctl -u cinebook -n 100`
- nginx errors: `sudo tail -n 50 /var/log/nginx/error.log`
- Test the API directly on the server: `curl http://127.0.0.1:8000/api/movies`

## Optional: HTTPS (needs a domain name)

Point the domain's DNS to the Elastic IP, then run:

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d yourdomain.com
```

After that, change `CORS_ORIGINS` and `PUBLIC_SITE_URL` to `https://yourdomain.com` and restart the service.
