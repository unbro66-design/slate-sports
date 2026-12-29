import json
import os
import threading
import time
from flask import send_from_directory
from app import app, auto_settle_from_matches

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_JSON = os.path.join(BASE, "data.json")

@app.get("/")
def index():
    return send_from_directory(BASE, "index.html")

@app.get("/banner.png")
def banner():
    return send_from_directory(BASE, "banner.png")

def run_settle_from_disk():
    if os.path.exists(DATA_JSON):
        try:
            with open(DATA_JSON, encoding="utf-8") as f:
                payload = json.load(f)
            count = auto_settle_from_matches(payload.get("matches", []))
            if count:
                print(f"[auto-settle] settled {count} bet(s)")
        except Exception as e:
            print(f"[auto-settle] error: {e}")

def auto_refresh_loop():
    while True:
        time.sleep(3600)
        try:
            import build
            build.main()
            run_settle_from_disk()
        except Exception as e:
            print(f"[auto-refresh] error: {e}")

if os.environ.get("ENABLE_AUTO_REFRESH", "1") == "1":
    t = threading.Thread(target=auto_refresh_loop, daemon=True)
    t.start()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    app.run(host="0.0.0.0", port=port)
