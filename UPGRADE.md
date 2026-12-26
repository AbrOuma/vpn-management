# Upgrading from the version before the rebuild

Your servers, devices, users, admins and API tokens are kept. There are two ways.

## Next to the old site (safer)

The new version runs as a second service with a copy of the data. The old database is only read, so you can always go back.

1. **Create a second service** with the same `SECRET_KEY` as the old one, and an `ENCRYPTION_KEY`.
2. **Point `DATABASE_URL` at a new database** on the same PostgreSQL server, for example `.../railway_new`. It is created for you.
3. **Set `COPY_DATABASE_FROM`** to the name of the old database, for example `railway`. The data is copied on the first start and never again.
4. **Do step 5 below**, then stop the old service. Changes made in the old one after the copy are not carried over.

To try the copy first, run this on a computer that can reach the old database. It writes into a local file:

```bash
DATABASE_URL=sqlite:///data/live-copy.sqlite3 python manage.py copy_database --from-env-file .env
```

## In place

1. **Back up the database.** Also write down the current `SECRET_KEY`. Your stored keys were encrypted with it, so do not change it yet.
2. **Set `ENCRYPTION_KEY`** to a long random text if it is not set, and back it up.
3. **Deploy.** Run `pip install -r requirements.txt` and `python manage.py migrate`.
4. **Run `python manage.py reencrypt_keys`.** After this, `SECRET_KEY` can be changed safely.
5. **Open each server.** The page shows what differs between the app and the server.
   - Import unknown peers, or remove them.
   - Then press Sync. It does not disconnect anyone. Devices that were disabled or revoked in the old version lose their access now, and so do all devices of suspended users.
6. **Set up the scheduled job** described under Deployment in the README. It replaces `check_server_health` and `expire_idle_devices`. The old names still work, but run all jobs now.

## Things that work differently

- The SSH user needs full passwordless sudo.
- Online status comes from WireGuard's own counters, so phones that ignore ping are shown correctly. A device that disconnects shows as offline in about half a minute while a page is open.
- Read Only admins can no longer see keys or configs, or change anything through the API.
- `/api/v1/users/` (admin accounts) now needs a Super Admin. The people who own devices are at `/api/v1/vpn-users/`.
- Setup links open with a button, and work in one browser for 30 minutes after that.
- Revoking a device is final.
- Departments are now called groups. The API field `department` on VPN users is now `group`.
- Devices can send all their internet traffic through the VPN, or only traffic for the VPN network. Existing devices keep the second one.
- A change that did not reach a server is tried again until it works. Differences that were there before the upgrade wait for your Sync.
- The setting `TIME_ZONE` decides when a day ends. It is UTC if you do not set it.
- Getting an API token for an account with two-step sign-in also needs a `code`.
- Admins get a link to choose their own password. You no longer type one for them. Existing passwords keep working.
- Devices moved from `/dashboard/` to `/devices/`. Old bookmarks still work.
