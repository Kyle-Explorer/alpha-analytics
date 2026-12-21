"""Optional external dead-man checks. Never put ping URLs in HTTP client logs."""

import http.client
import os
import re

from collector.cloud_cycle import report


def ping(channel: str):
    url = os.getenv(f"ALPHA_HC_{channel}_URL")
    if not url:
        return
    match = re.fullmatch(r"https://hc-ping\.com/([0-9a-fA-F-]{36})", url)
    if not match:
        report(f"Invalid {channel} heartbeat URL", warning=True)
        return
    conn = http.client.HTTPSConnection("hc-ping.com", timeout=4)
    try:
        conn.request("GET", "/" + match[1])
        if conn.getresponse().status != 200:
            report(f"{channel} heartbeat rejected", warning=True)
    except (OSError, http.client.HTTPException):
        report(f"{channel} heartbeat unavailable", warning=True)
    finally:
        conn.close()
