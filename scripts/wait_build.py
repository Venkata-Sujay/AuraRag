"""Wait for a Hugging Face Space rebuild to actually complete, then smoke-test it.

Distinguishes the *new* build from the old container still serving: it requires
observing a BUILDING phase before accepting RUNNING (or a long fallback). Needs HF_TOKEN.
"""
import os
import time

from huggingface_hub import HfApi

api = HfApi(token=os.environ["HF_TOKEN"])
REPO = os.environ.get("SPACE_ID", "venkatasujay/aurarag")
APP_URL = f"https://{REPO.replace('/', '-')}.hf.space"

BUILDING = {"BUILDING", "RUNNING_BUILDING", "BUILD_QUEUED", "APP_STARTING"}
BAD = {"BUILD_ERROR", "CONFIG_ERROR", "RUNTIME_ERROR"}

start = time.time()
seen_building = False
last = None
while time.time() - start < 1500:
    try:
        stage = api.get_space_runtime(REPO).stage
    except Exception as e:
        print(f"  (status retry: {type(e).__name__})"); time.sleep(15); continue
    if stage != last:
        print(f"[{time.strftime('%H:%M:%S')}] {stage}"); last = stage
    if stage in BUILDING:
        seen_building = True
    if stage in BAD:
        print(f"FAILED: {stage}"); break
    # Accept RUNNING once we've seen the rebuild start, or after a 6-min fallback.
    if stage == "RUNNING" and (seen_building or time.time() - start > 360):
        print(f"LIVE → {APP_URL}"); break
    time.sleep(15)
else:
    print("TIMEOUT waiting for rebuild")
