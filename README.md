<div align="center">

<img src="static/logo-tile.svg" width="96" alt="">

# VPN Manager

A self-hosted, open-source VPN management platform built with Django.
Manage WireGuard VPN servers, devices, and users through a clean web interface without ever touching the terminal.

![Python](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)
![Django](https://img.shields.io/badge/Django-6.0-092E20?logo=django&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?logo=postgresql&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-lightgrey)

</div>

---

## Overview

VPN Manager connects to your WireGuard VPN servers over SSH and manages them programmatically. You keep full ownership of your servers. This platform just gives you a dashboard to control them.

**Core workflow:**

```
Browser  ->  Django (self-hosted)  ->  SSH  ->  WireGuard Server (GCP / AWS / any VPS)
```

All server configuration is stored per-server in the database. There are no global environment variables for WireGuard. Each server carries its own SSH credentials, subnet, interface name, and keys.

---

## Features

### Servers
- Connect a server that already runs WireGuard. The app reads its settings and imports its peers
- Install WireGuard on an empty Debian or Ubuntu VM, or create a VM on GCP or AWS
- Changes are applied live, so connected devices stay connected
- Live status, an address map of the subnet, and warnings when the server differs from the app
- Peers the app does not know are never removed unless you ask for it
- A backup of the config at every change, and one click to restore it, also onto a new empty VM
- Data usage per day and per device
- Email alerts when a server goes down or recovers
- Your own name and logo, changed in the app

### Devices and users
- Enable, disable, revoke and delete devices, one by one or in bulk
- Send all internet traffic through the VPN, or only traffic for the VPN network, per server or per device
- Every access change is confirmed on the server. If it did not work, the app says so and keeps trying
- Groups that limit what their users can reach, down to single addresses and ports, enforced by the server
- A last day with access for a user or a device
- Site gateways with LAN networks behind them, and preshared keys, are supported for imported peers
- Suspending a user cuts off all their devices
- Devices that do not connect for 30 days are disabled

### Setup links and portal
- Single-use setup links by email, with a QR code and a config file
- A portal where people sign in with an email link and set up their own devices
- People ask for a new device in the portal, and an admin approves it with one click

### API and roles
- Two-step sign-in with an authenticator app and recovery codes
- Token API, see [docs/api.md](docs/api.md)
- Three roles: Super Admin, Network Admin and Read Only. Read Only cannot change anything or see keys
- Admins are invited with a one-time link and choose their own password

### Security
- WireGuard and SSH keys are encrypted with AES-256-GCM
- The SSH identity of each server is recorded and checked on every connection
- Keys never appear in the process list of the server
- All changes are kept in an activity log

---

## Tech Stack

| Layer | Technology |
|---|---|
| Framework | Django 6 |
| Database | PostgreSQL, or SQLite to try it out |
| API | Django REST Framework |
| SSH | Paramiko |
| Cloud (GCP) | `google-cloud-compute` |
| Cloud (AWS) | `boto3` |
| Email | Resend, SendGrid or any SMTP server |
| Static files | Whitenoise |
| Web server | Gunicorn |
| Frontend | Bootstrap 5 |

---

## Project Structure

```
apps/accounts     Admin sign-in, roles, activity log, overview page
apps/users        VPN users and groups
apps/server       Servers, live status, import, setup of new servers
apps/devices      Devices and every change of access (services.py)
apps/invites      Setup links and client configs
apps/portal       User portal
apps/api          REST API
wireguard/        SSH, WireGuard config, sync (manager.py), cloud setup
static/css/app.css, static/js/app.js    The whole interface
tests/            Tests with a WireGuard server in memory
```

---

## Install with Docker

You need [Docker](https://docs.docker.com/get-docker/). Nothing has to be configured to try it:

```bash
git clone https://github.com/AbrOuma/vpn-management.git
cd vpn-management
docker compose up -d
docker compose logs web
```

The log shows an address and a **setup code**. Open the address, enter the code and create the first admin. The app creates its own secret keys and keeps them in the `keys` volume.

### Put it on a server

Until HTTPS is on, the app only answers on the machine it runs on. To open it to others, point a domain at the server, allow ports 80 and 443, and create a file called `.env` next to `docker-compose.yml`:

```bash
COMPOSE_PROFILES=https
DOMAIN=vpn.example.com
PUBLIC_URL=https://vpn.example.com
TIME_ZONE=Africa/Nairobi
DB_PASSWORD=choose-a-long-one-before-the-first-start
```

Run `docker compose up -d` again. The certificate is created and renewed for you.

### Back up and update

```bash
docker compose exec -T db pg_dump -U wireguard wireguard > backup.sql
docker compose cp web:/data ./keys-backup
git pull
docker compose up -d --build
```

Keep `keys-backup` somewhere safe and apart from the database. Without it, the stored keys cannot be read.

---

## Run without Docker

For development, with Python 3.12 or newer. It uses SQLite and needs no configuration:

```bash
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
python manage.py migrate
python manage.py first_admin    # Shows the address and setup code
python manage.py runserver
```

Run the tests with `python manage.py test`.

---

## Environment Variables

All of them are optional with Docker.

| Variable | Description |
|---|---|
| `PUBLIC_URL` | The address people open, e.g. `https://vpn.example.com` |
| `TIME_ZONE` | Decides when a day ends, e.g. `Africa/Nairobi`. Default `UTC` |
| `REQUIRE_TWO_STEP` | `true` makes every admin set up two-step sign-in |
| `IDLE_DEVICE_DAYS` | Disable devices after this many days without a connection. Default 30, `0` turns it off |
| `RESEND_API_KEY` | Send through [Resend](https://resend.com). Works on every host, because it uses HTTPS |
| `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` | Any SMTP server. The port is 587 unless you set another one. Railway blocks SMTP below its Pro plan |
| `SENDGRID_API_KEY` | Send through SendGrid instead |
| `DEFAULT_FROM_EMAIL` | Sender address for outgoing email |
| `SECRET_KEY` | Django secret key |
| `ENCRYPTION_KEY` | Protects all stored keys. Any long random text. Back it up, because nothing can be decrypted without it |
| `DATA_DIR` | Folder where the app creates and keeps those two keys when they are not set |
| `DATABASE_URL` | PostgreSQL connection string |
| `DJANGO_SETTINGS_MODULE` | `config.settings.production` or `config.settings.development` |
| `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS` | More host names and addresses, separated by commas. `PUBLIC_URL` is already included |

To set up Resend, add your domain there, create an API key with **Sending access**, and run `python manage.py setup_email`. It sends a test email and saves the settings in `.env` when that works. With Docker or on Railway, set `RESEND_API_KEY` and `DEFAULT_FROM_EMAIL` instead.

Without email, copy setup links from the device page and send them yourself. Alerts and portal logins need email.

**Generating a key:**

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

---

## Other hosts

Run these in your host's settings:

| Setting | Value |
|---|---|
| Start command | `gunicorn config.wsgi:application` |
| Before each deploy | `python manage.py migrate --noinput` |
| Scheduled job, every 5 minutes | `python manage.py monitor` |

`monitor` checks every server, sends alerts, retries failed changes, ends access on its last day and disables idle devices. **Run it always.** Without it, these things only happen while someone has the app open, and the overview page warns about it. Where a scheduler is not available, run `python manage.py monitor --every 60` as a second process.

**Railway** builds the included `Dockerfile`, so leave the start command empty. Add a PostgreSQL database and set these variables:

| Variable | Value |
|---|---|
| `DATABASE_URL` | `${{Postgres.DATABASE_URL}}` |
| `SECRET_KEY`, `ENCRYPTION_KEY` | Two different long random texts. Keep a copy, because stored keys cannot be read without them |
| `PUBLIC_URL` | The address people will use, for example `https://vpn.example.com` |
| `PORT` | `8000` |
| `RUN_JOBS` | `true`, which runs the background checks in the same container |

Set the health check path to `/healthz`. The deploy log shows the setup code for the first admin.

---

## Server requirements

- WireGuard managed by `wg-quick`, with its config in `/etc/wireguard`
- Debian or Ubuntu, if the app should install WireGuard
- An SSH user with passwordless sudo, because the app replaces the config and updates the interface as root:

```
your-ssh-user ALL=(root) NOPASSWD: ALL
```

Save that line with `sudo visudo -f /etc/sudoers.d/wireguard-manager`. The app also accepts `root` as the SSH user.

---

## Group limits

A limited group reaches only the addresses and ports you list. The app writes the rules to `iptables` on the WireGuard server, in chains that start with `WGM-`, and a `PreUp` line loads them before WireGuard starts, also after a reboot. Every check compares them, and puts them back when something removed them. Servers without limited devices get no rules.

## Who gets which account

- **Admins** sign in to this dashboard. The first one is created with the setup code and is a Super Admin. After that, a Super Admin adds others under **Admins** and picks their role. Each person gets a link, by email or copied, and chooses their own password. The link works once and expires after 48 hours. Nobody can sign up by themselves.
- **Users** only connect to the VPN. They have no password here and get a setup link for each device.

Keep at least two Super Admins, so one can help the other back in.

## Locked out?

```bash
python manage.py reset_two_step you@example.com    # Lost phone and recovery codes
python manage.py changepassword you@example.com    # Lost password
```

With Docker, put `docker compose exec web` in front.

---

## API

The REST API is available at `/api/v1/`.

### Authentication

```http
POST /api/v1/auth/token/
Content-Type: application/json

{
  "email": "admin@example.com",
  "password": "yourpassword",
  "code": "123456"
}
```

`code` is only needed when the account uses two-step sign-in.

Use the token in subsequent requests:

```http
Authorization: Token <your-token>
```

### Roles

| Role | Permissions |
|---|---|
| `SUPER_ADMIN` | Full access including admin management |
| `NETWORK_ADMIN` | Read and write access to servers, devices, users |
| `READ_ONLY` | Read-only access to all resources |

The full list of endpoints is in [docs/api.md](docs/api.md). Tokens are managed under **API access** in the dashboard.

---

## Contributing

Contributions are welcome. Please open an issue first to discuss what you would like to change.

1. Fork the repository
2. Create a feature branch: `git checkout -b feature/your-feature`
3. Commit your changes: `git commit -m "Add your feature"`
4. Push to your fork: `git push origin feature/your-feature`
5. Open a pull request

---

## License

MIT License. See [LICENSE](LICENSE) for details.

"WireGuard" and the "WireGuard" logo are registered trademarks of Jason A. Donenfeld. This project is independent and is not made or approved by the [WireGuard project](https://www.wireguard.com/).
