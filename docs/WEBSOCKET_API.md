# WebSocket API Documentation

## Connection

### URL
```
ws://localhost:8000/ws?telegram_user_id=123456
```

OR by username:
```
ws://localhost:8000/ws?username=josef2000
```

### Query Parameters
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `telegram_user_id` | number | Yes* | Telegram user ID |
| `username` | string | Yes* | Username (alternative to user_id) |
| `device_info` | string | No | Device description (default: "Unknown device") |
| `session_id` | string | No | Custom session ID (auto-generated if omitted) |

---

## Message Flow

### 1. Connect → Receive Status
Server sends immediately after connection:

```json
{
  "type": "status",
  "ui_connected": true,
  "permission": "approved",
  "session_id": "a1b2c3d4e5f6",
  "user_info": {
    "telegram_id": "123456",
    "username": "josef2000",
    "file_message_id": "12345"
  },
  "permission_sent": false
}
```

### 2. If Approved → Receive File
Server sends user's saved file:

```json
{
  "type": "file",
  "file_base64": "eyJ0b2RvcyI6W3siY29tcGxldGVkIjp0cnVlfV19",
  "file_name": "backup.json"
}
```

### 3. Permission Pending
User must approve in Telegram bot. Client polls status or waits for update.

---

## Client Messages (Send to Server)

### Request Permission
```json
{
  "type": "request",
  "device_info": "My Chrome Browser"
}
```

### Ping (Keep-alive)
```json
{
  "type": "ping"
}
```
Response:
```json
{
  "type": "pong",
  "t": "2025-01-15T12:00:00+03:00"
}
```

### Save File
```json
{
  "type": "save",
  "file_base64": "eyJkYXRhIjoi...base64...",
  "file_name": "backup.json"
}
```
Response:
```json
{
  "type": "save_result",
  "ok": true,
  "file_id": "msg_12345",
  "file_name": "backup.json"
}
```

---

## Permission States

| State | Description |
|-------|-------------|
| `pending` | Waiting for user to approve in Telegram |
| `approved` | Access granted, can sync data |
| `denied` | Access denied |

---

## Error Codes (WebSocket Close)

| Code | Meaning |
|------|---------|
| 4404 | User not found (invalid username) |
| 4400 | Missing required parameter |
