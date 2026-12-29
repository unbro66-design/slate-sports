import os
import threading
import time
from flask import send_from_directory
from app import app

BASE = os.path.dirname(os.path.abspath(__file__))

@app.get("/")
def index():
    return send_from_directory(BASE, "index.html")

@app.get("/banner.png")
def banner():
    return send_from_directory(BASE, "banner.png")

def auto_refresh_loop():
    # Wait 1 hour between refreshes so initial boot is instant
    while True:
        time.sleep(3600)
        try:
            import build
            build.main()
        except Exception as e:
            print(f"[auto-refresh] error: {e}")

if os.environ.get("ENABLE_AUTO_REFRESH", "1") == "1":
    t = threading.Thread(target=auto_refresh_loop, daemon=True)
    t.start()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    app.run(host="0.0.0.0", port=port)
