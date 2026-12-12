import asyncio
import json
import sys

import websockets

from . import execute, options

try:
    result = asyncio.run(execute(options()))
except ValueError as exc:
    sys.exit(str(exc))
except (OSError, TimeoutError, websockets.WebSocketException):
    sys.exit("Voice probe stopped on a network or time limit. No retries.")
print(json.dumps(result, indent=2))
if "stopped" in result or any(
    "error" in row for rows in result["cases"].values() for row in rows
):
    sys.exit(1)
