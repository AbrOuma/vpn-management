# API Reference

The VPN Manager REST API allows you to manage servers, devices, and users programmatically. All endpoints are available at `/api/v1/`.

---

## Authentication

The API uses token-based authentication. Include the token in every request header:

```http
Authorization: Token <your-token>
```

### Obtain a token

```http
POST /api/v1/auth/token/
```

**Request body:**

```json
{
  "email": "admin@example.com",
  "password": "yourpassword"
}
```

An account with two-step sign-in also sends `"code"` with the current 6 digits.

**Response:**

```json
{
  "token": "9944b09199c62bcf9418ad846dd0e4bbdfc6ee4b"
}
```

**Error responses:**

| Status | Meaning |
|---|---|
| `400` | Email or password missing |
| `401` | Invalid credentials |

Tokens can also be generated and revoked from the dashboard under **Settings -> API Tokens**.

---

## Roles and permissions

| Role | Access |
|---|---|
| `SUPER_ADMIN` | Full access to all endpoints |
| `NETWORK_ADMIN` | Everything except `/users/`, which manages admin accounts |
| `READ_ONLY` | Read-only - `GET` requests only, and no access to device configs |

All endpoints require authentication. Unauthenticated requests return `401`.

---

## Servers

### List servers

```http
GET /api/v1/servers/
```

Returns all registered servers ordered by name.

**Response:**

```json
[
  {
    "id": 1,
    "name": "GCP Primary",
    "public_ip": "34.123.45.67",
    "interface_name": "wg0",
    "listen_port": 51820,
    "vpn_subnet": "10.128.10.0/24",
    "server_ip": "10.128.10.1",
    "address": "10.128.10.1/24",
    "public_key": "abc123...",
    "dns_servers": "1.1.1.1,8.8.8.8",
    "mtu": 1420,
    "provisioning_status": "provisioned",
    "state": "up",
    "sync_state": "synced",
    "peers_online": 12,
    "checked_at": "2026-12-25T08:00:00Z"
  }
]
```

---

### Get server

```http
GET /api/v1/servers/<id>/
```

Returns a single server by ID.

---

### Delete server

```http
DELETE /api/v1/servers/<id>/
```

Removes the server from the database only. The VM is not affected.

**Response:** `204 No Content`

---

### Sync server

```http
POST /api/v1/servers/<id>/sync/
```

Makes the server match the devices in the app without disconnecting anyone. Peers the app does not know are left alone and counted in `unknown_peers`.

**Response:**

```json
{
  "status": "synced",
  "peers": 24,
  "removed": 1,
  "unknown_peers": 0
}
```

**Error response (`502`):**

```json
{
  "error": "Connection refused"
}
```

---

### Server health check

```http
GET /api/v1/servers/<id>/health/
```

Checks whether WireGuard is running on the server and refreshes peer stats.

**Response:**

```json
{
  "running": true,
  "stats_updated": 24,
  "peers_online": 12,
  "sync_state": "synced",
  "pending_changes": 0,
  "unknown_peers": 0
}
```

**Error response (`502`):**

```json
{
  "error": "SSH timeout"
}
```

---

## Devices

### List devices

```http
GET /api/v1/devices/
```

Staff users receive all devices. Non-staff users receive only their own devices.

**Response:**

```json
[
  {
    "id": "0d137bae-4f6c-4f07-a471-94a5ac58828e",
    "name": "John's Laptop",
    "device_type": "laptop",
    "status": "active",
    "ip_address": "10.128.10.5",
    "public_key": "xyz789...",
    "has_access": true,
    "online": true,
    "server": 1,
    "server_name": "GCP Primary",
    "user": "7c0e1f0e-52c5-4b57-9d0f-0f2c7f1d8a11",
    "user_email": "john@example.com",
    "traffic": "",
    "access_until": null,
    "last_handshake": "2026-12-25T08:00:00Z",
    "last_seen": "2026-12-25T08:01:40Z",
    "bytes_received": 1048576,
    "bytes_sent": 2097152,
    "created_at": "2025-01-15T10:30:00Z"
  }
]
```

---

### Create device

```http
POST /api/v1/devices/
```

**Request body:** `name`, `server` (ID), and optionally `device_type` (`laptop`, `phone`, `tablet`, `server`, `other`), `user` (VPN user ID), `traffic` (`vpn` for the VPN network only, `all` for all internet traffic, empty for the server default) and `access_until` (last day with access, `2027-01-31`).

**Response:** `201 Created` with the device. If the server could not be updated, the answer is `502` with the device and an `error`. The device exists then, but cannot connect until the server is synced.

---

### Delete device

```http
DELETE /api/v1/devices/<uuid>/
```

Removes access first, then the record. Nothing is deleted when the server cannot be reached.

**Response:** `204 No Content`

---

### Get device

```http
GET /api/v1/devices/<uuid>/
```

Returns a single device. Staff can access any device. Non-staff can only access their own.

---

### Enable device

```http
POST /api/v1/devices/<uuid>/enable/
```

Sets the device status to `active` and syncs the server.

**Response:**

```json
{
  "status": "active"
}
```

---

### Disable device

```http
POST /api/v1/devices/<uuid>/disable/
```

Sets the device status to `disabled` and syncs the server.

**Response:**

```json
{
  "status": "disabled"
}
```

---

### Revoke device

```http
POST /api/v1/devices/<uuid>/revoke/
```

Sets the device status to `revoked` and removes the peer from the server. This is permanent.

**Response:**

```json
{
  "status": "revoked"
}
```

---

### Download device config

```http
GET /api/v1/devices/<uuid>/config/
```

Returns the WireGuard client configuration file content for the device. Staff can access any device config. Non-staff can only access their own.

**Response:**

```json
{
  "config": "[Interface]\nPrivateKey = ...\nAddress = 10.128.10.5/32\n\n[Peer]\n..."
}
```

---

## VPN users

The people who own devices.

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/v1/vpn-users/` | List VPN users |
| `POST` | `/api/v1/vpn-users/` | Create one with `full_name`, `email` and optionally `group` (ID) and `access_until` |
| `GET` | `/api/v1/vpn-users/<uuid>/` | Get one |
| `POST` | `/api/v1/vpn-users/<uuid>/suspend/` | Cut off all their devices |
| `POST` | `/api/v1/vpn-users/<uuid>/activate/` | Give their devices access again |

---

## Admin accounts

The people who sign in to the dashboard. These endpoints need the `SUPER_ADMIN` role.

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/v1/users/` | List accounts |
| `GET` | `/api/v1/users/<id>/` | Get one |
| `POST` | `/api/v1/users/<id>/suspend/` | Block sign-in and delete the API token. Not possible for your own account |
| `POST` | `/api/v1/users/<id>/activate/` | Allow sign-in again |

---

## Error responses

All endpoints follow a consistent error format:

```json
{
  "error": "Description of what went wrong"
}
```

Common status codes:

| Status | Meaning |
|---|---|
| `400` | Bad request - missing or invalid input |
| `401` | Unauthenticated - token missing or invalid |
| `403` | Forbidden - insufficient permissions |
| `404` | Resource not found |
| `409` | The device config is not available, for example because the device was imported |
| `502` | The WireGuard server could not be updated or reached. After an access change this means access has NOT changed on the server yet |

---

## Rate limiting

The token endpoint allows 20 requests per hour from one address. Other endpoints allow 1000 per hour for each account.

---

## Example: full onboarding flow

The following sequence creates a user, creates a device, and retrieves the config - suitable for an automated onboarding script.

**1. Obtain a token:**

```bash
curl -X POST https://yourdomain.com/api/v1/auth/token/ \
  -H "Content-Type: application/json" \
  -d '{"email": "admin@example.com", "password": "yourpassword"}'
```

**2. List available servers to get the server ID:**

```bash
curl https://yourdomain.com/api/v1/servers/ \
  -H "Authorization: Token <your-token>"
```

**3. Create the user:**

```bash
curl -X POST https://yourdomain.com/api/v1/vpn-users/ \
  -H "Authorization: Token <your-token>" -H "Content-Type: application/json" \
  -d '{"full_name": "John Doe", "email": "john@example.com"}'
```

**4. Create the device:**

```bash
curl -X POST https://yourdomain.com/api/v1/devices/ \
  -H "Authorization: Token <your-token>" -H "Content-Type: application/json" \
  -d '{"name": "John laptop", "device_type": "laptop", "server": 1, "user": "<user-id>"}'
```

**5. Retrieve the new device config:**

```bash
curl https://yourdomain.com/api/v1/devices/<uuid>/config/ \
  -H "Authorization: Token <your-token>"
```

**6. Revoke access when the user leaves:**

```bash
curl -X POST https://yourdomain.com/api/v1/devices/<uuid>/revoke/ \
  -H "Authorization: Token <your-token>"
```
