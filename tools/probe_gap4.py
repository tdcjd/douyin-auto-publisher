import asyncio, sys, time
sys.path.insert(0, ".")
from core.jobs import JobManager
from core.browser import BrowserManager
from core.runner import RUNNER
import core.store as store
from core import doubaoquota
store.get_account = lambda aid: {"id": aid or "acc1", "display_name": "测试号", "status": "ready"}
doubaoquota.info = lambda aid: {"count": 0, "limit": 5, "left": 5, "full": False}

jm = JobManager(RUNNER, BrowserManager())
seen = []
async def fake_core(job, req):
    seen.append(req["url"]); job.set(status="success")
jm._pipeline_core = fake_core
jm.browsers.close_all = lambda: asyncio.sleep(0)

job = jm._new_job(kind="pipeline", nickname="间隔测试")
t0 = time.time()
# 用 1/3600 小时 ≈ 1 秒来验证"会等"
asyncio.run(jm._run_picks_batch(job, {
    "items": [{"url": "https://x/a?id=1"}, {"url": "https://x/b?id=2"}],
    "publish_account_id": "acc1", "buyin_account_id": "acc2", "doubao_account_id": "acc3",
    "cart": True, "schedule_hours": 1/3600,
}))
dur = time.time() - t0
print("  发了:", seen)
print("  总耗时: %.1f 秒（应 >1 秒，说明真的等了）" % dur)
for ln in (job.logs or []):
    m = ln.get("msg") if isinstance(ln, dict) else ln
    if "间隔" in str(m) or "等待" in str(m):
        print("   ", str(m)[:88])
