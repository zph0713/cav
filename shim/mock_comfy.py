"""假 ComfyUI：仅用于离线验证 comfy-gateway 的完整链路（不做真实推理）。

提供：/upload/image、/prompt、/history/{id}、/view、/system_stats
/history 会在 PROMPT 后 DELAY 秒返回 completed，产物用 SAMPLE 指定的真实 mp4。
"""
import json, os, time, uuid
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
import uvicorn

app = FastAPI()
JOBS: dict[str, float] = {}
SAMPLE = os.environ.get("SAMPLE_MP4", "/sample/clip.mp4")
DELAY = float(os.environ.get("DELAY", "6"))


@app.get("/system_stats")
def stats():
    return {"system": {"os": "mock", "comfyui_version": "mock"}}


@app.post("/upload/image")
async def upload(req: Request):
    """不解析 multipart，直接吞掉字节（离线验证不需要真实图片）。"""
    raw = await req.body()
    return {"name": f"mock_{uuid.uuid4().hex[:8]}.png", "subfolder": "", "type": "input", "bytes": len(raw)}


@app.post("/prompt")
async def prompt(req: Request):
    body = await req.json()
    pid = uuid.uuid4().hex
    JOBS[pid] = time.time()
    return {"prompt_id": pid, "number": len(JOBS), "node_errors": {}}


@app.get("/history/{pid}")
def history(pid: str):
    if pid not in JOBS:
        return {}
    if time.time() - JOBS[pid] < DELAY:
        return {pid: {"status": {"completed": False, "status_str": "in_progress"}}}
    return {pid: {"status": {"completed": True, "status_str": "success"},
                  "outputs": {"17": {"videos": [{"filename": "mock.mp4", "subfolder": "", "type": "output"}]}}}}


@app.get("/view")
def view(filename: str, subfolder: str = "", type: str = "output"):
    if not os.path.exists(SAMPLE):
        return JSONResponse(status_code=404, content={"error": "no sample"})
    return FileResponse(SAMPLE, media_type="video/mp4")


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8099, log_level="warning")
