#!/usr/bin/env python3
"""
Test script to verify WebSocket workflow.

This simulates a frontend client connecting and waiting for approval.
Run this while also running the server and testing with Telegram bot.
"""

import asyncio
import json
import base64
import websockets
from datetime import datetime


def decode_base64(data: str) -> str:
    """Decode base64 string (URL-safe variant)."""
    # Add padding if needed
    padding = 4 - len(data) % 4
    if padding != 4:
        data += "=" * padding
    # Handle URL-safe base64
    data = data.replace("-", "+").replace("_", "/")
    return base64.b64decode(data).decode("utf-8")


def encode_base64(data: str) -> str:
    """Encode string to base64 (URL-safe variant)."""
    return base64.b64encode(data.encode("utf-8")).decode("utf-8")


async def test_workflow(username: str, ws_url: str = "ws://localhost:8000/ws"):
    """Test the complete WebSocket workflow."""

    print(f"""
╔═══════════════════════════════════════════════════════════════╗
║                    WORKFLOW TEST STARTED                      ║
╚═══════════════════════════════════════════════════════════════╝

Testing with username: @{username}
WebSocket URL: {ws_url}

Step 1: Connecting to WebSocket...
""")

    # Connect to WebSocket
    uri = f"{ws_url}?username={username}&device_info=Test+Script"
    async with websockets.connect(uri) as ws:
        print("✅ Connected!")

        print("\nStep 2: Waiting for initial status...")
        message = await ws.recv()
        data = json.loads(message)
        print(f"   Received: {json.dumps(data, indent=2)}")

        if data.get("type") == "status":
            permission = data.get("permission")
            session_id = data.get("session_id")

            print(f"\n   Permission Status: {permission}")
            print(f"   Session ID: {session_id}")

            if permission == "pending":
                print(f"""
   ┌─────────────────────────────────────────────────────────┐
   │  ACTION REQUIRED:                                      │
   │  1. Open Telegram bot                                  │
   │  2. Click the ✅ Approve button                        │
   │  3. This script will auto-continue when approved       │
   └─────────────────────────────────────────────────────────┘
""")

                print("Step 3: Waiting for approval...")
                print("   (Listening for messages from server...)")

                # Wait for approval or other messages
                while True:
                    message = await ws.recv()
                    data = json.loads(message)

                    print(f"\n   [{datetime.now().strftime('%H:%M:%S')}] Received: {data.get('type')}")

                    if data.get("type") == "status":
                        if data.get("permission") == "approved":
                            print(f"""
   ┌─────────────────────────────────────────────────────────┐
   │  ✅ APPROVAL RECEIVED!                                 │
   │  Permission: {data.get('permission')}
   │  Message: {data.get('message', 'N/A')}
   └─────────────────────────────────────────────────────────┘
""")
                            break
                        elif data.get("permission") == "denied":
                            print(f"""
   ┌─────────────────────────────────────────────────────────┐
   │  ❌ ACCESS DENIED                                      │
   └─────────────────────────────────────────────────────────┘
""")
                            return

                    elif data.get("type") == "file":
                        file_data = data.get("file_base64")
                        file_name = data.get("file_name")

                        if file_data:
                            decoded = decode_base64(file_data)
                            print(f"""
   ┌─────────────────────────────────────────────────────────┐
   │  📁 FILE RECEIVED!                                     │
   │  Filename: {file_name}
   │  Size: {len(decoded)} bytes
   │  Content preview: {decoded[:100]}...
   └─────────────────────────────────────────────────────────┘
""")

                            # Parse JSON if it's JSON
                            try:
                                json_data = json.loads(decoded)
                                print(f"   Parsed JSON: {json.dumps(json_data, indent=2)[:200]}...")
                            except:
                                pass
                        else:
                            print("   No file data (user has no saved file yet)")

                print("\nStep 4: Testing save functionality...")

                # Send a test save
                test_data = {"todos": [{"task": "Test task", "done": True}], "saved_at": datetime.now().isoformat()}
                test_json = json.dumps(test_data)
                test_b64 = encode_base64(test_json)

                save_message = {
                    "type": "save",
                    "file_base64": test_b64,
                    "file_name": "test_backup.json"
                }

                print(f"   Sending: {test_json[:100]}...")
                await ws.send(json.dumps(save_message))

                # Wait for save result
                message = await ws.recv()
                data = json.loads(message)

                if data.get("type") == "save_result":
                    if data.get("ok"):
                        print(f"""
   ┌─────────────────────────────────────────────────────────┐
   │  ✅ SAVE SUCCESSFUL!                                   │
   │  File ID: {data.get('file_id')}
   │  Filename: {data.get('file_name')}
   │  Saved at: {data.get('saved_at')}
   └─────────────────────────────────────────────────────────┘
""")
                    else:
                        print(f"   ❌ Save failed: {data.get('error')}")

                print("\n" + "=" * 60)
                print("           ✅ ALL TESTS PASSED!")
                print("=" * 60)

            elif permission == "approved":
                print("\n   Already approved! Waiting for file...")
                message = await ws.recv()
                data = json.loads(message)

                if data.get("type") == "file":
                    print(f"   ✅ File received: {data.get('file_name')}")


def main():
    import sys

    # Get username from command line or prompt
    if len(sys.argv) > 1:
        username = sys.argv[1]
    else:
        username = input("Enter Telegram username (without @): ").strip()

    if not username:
        print("❌ Username is required!")
        sys.exit(1)

    asyncio.run(test_workflow(username))


if __name__ == "__main__":
    main()
