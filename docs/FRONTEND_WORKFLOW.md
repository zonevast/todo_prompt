# Frontend Workflow Guide

## Complete User Flow

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                          AUTHENTICATION & DATA SYNC                          │
└─────────────────────────────────────────────────────────────────────────────┘

  1. USER ENTERS USERNAME
     │
     ├─ Check cookies for existing username
     │  └─ If found → skip to step 3
     │
     └─ If not found → send to /resolve endpoint
        GET /resolve?username=josef2000
        ← Returns user info (telegram_user_id, first_name, etc.)
        ← Store username in cookies

  2. CONNECT WEBSOCKET
     │
     └─ ws://localhost:8000/ws?username=josef2000&device_info=MyBrowser
        │
        ├─ Server sends: {type: "status", permission: "pending"}
        │  └─ UI shows: "Waiting for approval..."
        │
        └─ Server sends request to Telegram bot with approve/deny buttons

  3. USER APPROVES IN TELEGRAM
     │
     ├─ User opens Telegram bot
     ├─ User clicks "✅ Approve" button
     │
     └─ Server automatically sends to WebSocket:
        ├─ {type: "status", permission: "approved"}
        └─ {type: "file", file_base64: "...", file_name: "backup.json"}

  4. UI LOADS DATA
     │
     ├─ Decode base64 file
     ├─ Parse JSON
     ├─ Display data to user
     │
     └─ Enable "Save" button

  5. USER CLICKS SAVE
     │
     └─ Send to WebSocket:
        {type: "save", file_base64: "...", file_name: "backup.json"}
        │
        └─ Server responds:
           {type: "save_result", ok: true, file_id: "...", file_name: "..."}

  6. DATA SYNCED
     │
     └─ File saved to Telegram cloud storage
        └─ Available on next connection
```

---

## WebSocket Message Reference

### Connection

```javascript
const ws = new WebSocket(
  'ws://localhost:8000/ws?' +
  'username=josef2000&' +
  'device_info=Chrome+on+Windows'
);
```

### Messages FROM Server

#### 1. Status (always sent first)
```json
{
  "type": "status",
  "permission": "pending | approved | denied",
  "ui_connected": true,
  "session_id": "abc123...",
  "user_info": {...},
  "message": "Optional message"
}
```

#### 2. File (sent after approval)
```json
{
  "type": "file",
  "file_base64": "eyJ0b2RvcyI6W3siY29tcGxldGVkIjp0cnVlfV19",
  "file_name": "backup.json"
}
```

#### 3. Save Result
```json
{
  "type": "save_result",
  "ok": true,
  "file_id": "...",
  "file_name": "backup.json"
}
```

#### 4. Pong
```json
{
  "type": "pong",
  "t": "2025-01-15T12:00:00+03:00"
}
```

### Messages TO Server

#### 1. Ping (keep-alive)
```json
{
  "type": "ping"
}
```

#### 2. Save File
```json
{
  "type": "save",
  "file_base64": "base64_encoded_content",
  "file_name": "backup.json"
}
```

---

## Example Implementation

```javascript
let ws = null;
let userData = null;
let sessionInfo = null;

// Connect to WebSocket
function connect(username) {
  ws = new WebSocket(`ws://localhost:8000/ws?username=${username}&device_info=${getDeviceInfo()}`);

  ws.onopen = () => console.log('Connected');

  ws.onmessage = (event) => {
    const data = JSON.parse(event.data);

    switch (data.type) {
      case 'status':
        sessionInfo = data;
        handleStatusChange(data);
        break;

      case 'file':
        userData = JSON.parse(atob(data.file_base64));
        renderData(userData);
        enableSaveButton();
        break;

      case 'save_result':
        if (data.ok) {
          showSuccess('Saved successfully!');
        } else {
          showError(data.error);
        }
        break;
    }
  };

  ws.onerror = (error) => console.error('WebSocket error:', error);

  ws.onclose = () => {
    console.log('Disconnected');
    showReconnectButton();
  };
}

// Handle permission status
function handleStatusChange(data) {
  switch (data.permission) {
    case 'pending':
      showWaitingScreen();
      break;
    case 'approved':
      hideWaitingScreen();
      break;
    case 'denied':
      showDeniedScreen();
      break;
  }
}

// Save data
function saveData() {
  const json = JSON.stringify(userData);
  const base64 = btoa(json);

  ws.send(JSON.stringify({
    type: 'save',
    file_base64: base64,
    file_name: 'backup.json'
  }));
}

// Ping every 30 seconds to keep connection alive
setInterval(() => {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({type: 'ping'}));
  }
}, 30000);
```

---

## Cookie Storage

Store username in cookies after successful resolve:

```javascript
// After /resolve returns user info
document.cookie = `todo_username=${username}; max-age=${30 * 24 * 60 * 60}; path=/`;
```

Read on page load:

```javascript
function getStoredUsername() {
  const match = document.cookie.match(/todo_username=([^;]+)/);
  return match ? match[1] : null;
}
```

---

## Permission States

| State | UI Action |
|-------|-----------|
| `pending` | Show "Check Telegram bot to approve" screen |
| `approved` | Load data, enable edit/save |
| `denied` | Show "Access denied" with retry button |

---

## Error Handling

| Error | Code | Action |
|-------|------|--------|
| User not found | 4404 | Show "Please start the Telegram bot first" |
| Missing parameter | 4400 | Show "Invalid connection request" |
| Connection lost | - | Auto-reconnect with same username |
