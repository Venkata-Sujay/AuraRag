"""Poll the live app until it's back up with a clean (docs=0) stats footer."""
import json
import time
import urllib.request

URL = "https://venkatasujay-aurarag.hf.space/api/stats"
deadline = time.time() + 600
while time.time() < deadline:
    try:
        with urllib.request.urlopen(URL, timeout=10) as r:
            data = json.loads(r.read().decode())
        if isinstance(data, dict) and "embed_provider" in data:
            if data.get("docs") == 0:
                print(f"[{time.strftime('%H:%M:%S')}] CLEAN — {data}")
                break
            print(f"[{time.strftime('%H:%M:%S')}] up but docs={data.get('docs')} (old container)")
        else:
            print(f"[{time.strftime('%H:%M:%S')}] rebooting…")
    except Exception as e:
        print(f"[{time.strftime('%H:%M:%S')}] rebooting… ({type(e).__name__})")
    time.sleep(12)
else:
    print("TIMEOUT waiting for clean stats")
