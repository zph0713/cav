"""comfy-gateway —— ComfyUI 的 OpenAI 兼容网关

面向 Jellyfish（provider=openai + 自定义 base_url）暴露：

    GET  /v1/models                     模型清单
    POST /v1/videos                     创建视频任务  -> {"id": "...", "status": "queued"}
    GET  /v1/videos/{id}                查询状态      -> {"status": "queued|in_progress|completed|failed"}
    GET  /v1/videos/{id}/content        下载成片      -> video/mp4 字节流
    GET  /files/{id}.mp4                兼容直链

Jellyfish 侧字段依据（backend/app/core/integrations/）：
  - openai/video_payload.py  : body = {prompt, model, size:"720x1280", seconds:"5",
                                        input_reference:{image_url:"data:image/png;base64,..."}}
  - media_provider.py:96-97  : POST {base}/videos
  - media_provider.py:146-147: GET  {base}/videos/{id}   （status 取 state/status）
  - media_provider.py:169-171: 完成后再 GET {base}/videos/{id}/content（带 Bearer）
GPU 串行：单卡只跑一个任务，其余排队（SEMAPHORE）。
"""
from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
import uuid

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

COMFY = os.environ.get("COMFY_BASE", "http://192.168.0.3:8000").rstrip("/")
OUT = os.environ.get("GATEWAY_OUT", "/data/videos")
PUBLIC = os.environ.get("GATEWAY_PUBLIC", "http://172.17.0.1:7862").rstrip("/")
API_TOKEN = os.environ.get("GATEWAY_TOKEN", "")
FPS = int(os.environ.get("GATEWAY_FPS", "16"))

os.makedirs(OUT, exist_ok=True)

app = FastAPI(title="comfy-gateway")
TASKS: dict[str, dict] = {}
TASKS_LOCK = threading.Lock()
GPU = threading.Semaphore(1)          # 单卡串行
SUBMIT_LOCK = threading.Lock()

NEG_ZH = (
    "色调艳丽，过曝，静态，细节模糊不清，字幕，风格，作品，画作，画面，静止，整体发灰，最差质量，低质量，"
    "JPEG压缩残留，丑陋的，残缺的，多余的手指，画得不好的手部，画得不好的脸部，畸形的，毁容的，"
    "形态畸形的肢体，手指融合，静止不动的画面，杂乱的背景，三条腿，倒着走"
)

# 模型注册表：key -> 模板声明
MODELS: dict[str, dict] = {
    "wan22-i2v": {
        "kind": "i2v",
        "domain": "VideoGeneration",
        "output": "video",
        "label": "Wan2.2 I2V 14B（本地）",
        "high": "wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors",
        "low": "wan2.2_i2v_low_noise_14B_fp8_scaled.safetensors",
        "lora_high": "wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors",
        "lora_low": "wan2.2_i2v_lightx2v_4steps_lora_v1_low_noise.safetensors",
    },
    "anime-xl": {
        "kind": "t2i",
        "domain": "ImageGeneration",
        "output": "image",
        "label": "NoobAI-XL 动漫（本地）",
        "checkpoint": "noobaiXLNAIXL_vPred10Version.safetensors",
        "steps": 28,
        "cfg": 5.5,
        "sampler": "euler_ancestral",
        "scheduler": "normal",
        "prefix": "masterpiece, best quality, anime screencap, ",
    },
    "sdxl": {
        "kind": "t2i",
        "domain": "ImageGeneration",
        "output": "image",
        "label": "SDXL 文生图（本地）",
        "checkpoint": "SDXL.safetensors",
        "steps": 24,
        "cfg": 7.0,
        "sampler": "euler",
        "scheduler": "normal",
    },
}


# ---------------- 工具 ----------------

# ---------------- 配方注册表 ----------------
RECIPES_PATH = os.environ.get("RECIPES_PATH", "/app/recipes.json")
RECIPES: dict[str, dict] = {}


def load_recipes() -> dict[str, dict]:
    """从 recipes.json 载入配方；失败则回落到内置 MODELS。"""
    global RECIPES
    try:
        with open(RECIPES_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        items = data.get("recipes") if isinstance(data, dict) else data
        RECIPES = {str(r["id"]): r for r in (items or []) if r.get("id")}
        print(f"[recipes] loaded {len(RECIPES)}: {', '.join(RECIPES)}", flush=True)
    except FileNotFoundError:
        print(f"[recipes] {RECIPES_PATH} 不存在，使用内置 MODELS", flush=True)
        RECIPES = {}
    except Exception as exc:  # noqa: BLE001
        print(f"[recipes] 载入失败：{exc}", flush=True)
        RECIPES = {}
    return RECIPES


def _recipe_of(model: str) -> dict | None:
    return RECIPES.get((model or "").strip())


def _family(name: str) -> str:
    """按文件名猜底模族（safetensors 里没有 ss_base_model_version，只能靠命名）。"""
    n = (name or "").lower()
    rules = [
        ("wan2.2", "wan22"), ("wan", "wan"),
        ("ltx", "ltx2"),
        ("minimax_h3", "minimax_h3"), ("minimax", "minimax_h3"),
        ("qwen_image_edit", "qwen_image_edit"), ("qwen-image-edit", "qwen_image_edit"),
        ("qwen_image", "qwen_image"), ("qwen-image", "qwen_image"),
        ("krea2", "krea2"), ("krea", "krea2"),
        ("anima", "anima"),
        ("noobai", "sdxl_anime"), ("illustrious", "sdxl_anime"),
        ("z_image", "zimage"), ("z-image", "zimage"),
        ("gemma", "llm"), ("llama", "llm"),
        ("xl", "sdxl"), ("sdxl", "sdxl"),
    ]
    for key, fam in rules:
        if key in n:
            return fam
    return "unknown"


# 允许搭配的底模族（LoRA 族 -> 可挂载的底模族）
COMPAT = {
    "wan22": {"wan22"},
    "minimax_h3": {"minimax_h3"},
    "ltx2": {"ltx2"},
    "qwen_image": {"qwen_image"},
    "qwen_image_edit": {"qwen_image_edit"},
    "krea2": {"krea2"},
    "anima": {"anima", "sdxl_anime"},
    "sdxl_anime": {"sdxl_anime", "sdxl", "anima"},
    "sdxl": {"sdxl", "sdxl_anime", "anima"},
    "zimage": {"zimage"},
    "llm": set(),
    "unknown": {"sdxl", "sdxl_anime"},
}

load_recipes()  # 模块导入即载入配方


def _snap16(v: int) -> int:
    return max(16, int(round(v / 16.0)) * 16)


def _parse_size(size: str | None, ratio: str | None) -> tuple[int, int]:
    """'720x1280' / '1280x720' -> (w, h)，并按 16 对齐。"""
    if size:
        m = re.match(r"^\s*(\d+)\s*[x*]\s*(\d+)\s*$", str(size))
        if m:
            return _snap16(int(m.group(1))), _snap16(int(m.group(2)))
    return (704, 1280) if (ratio or "9:16") in ("9:16", "3:4") else (1280, 704)


def _frames(seconds) -> int:
    """秒 -> 16fps 帧数，对齐到 4k+1（Wan 要求）。"""
    try:
        sec = float(seconds or 5)
    except (TypeError, ValueError):
        sec = 5.0
    n = max(17, int(round(sec * FPS)))
    while (n - 1) % 4:
        n += 1
    return n


def _post_json(url: str, payload: dict, timeout: int = 120) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}
    )
    return json.load(urllib.request.urlopen(req, timeout=timeout))


def _get_json(url: str, timeout: int = 60) -> dict:
    return json.load(urllib.request.urlopen(url, timeout=timeout))


def _download(url: str, dest: str, timeout: int = 600) -> None:
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with urllib.request.urlopen(url, timeout=timeout) as r, open(dest, "wb") as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)


def _materialize_image(ref: str, task_id: str) -> str:
    """把首帧（data URL 或 http URL）落成本地 png。"""
    dest = os.path.join(OUT, "in", f"{task_id}.png")
    if ref.startswith("data:"):
        head, _, b64 = ref.partition(",")
        if "base64" not in head:
            raise ValueError("input_reference 只支持 base64 data URL")
        raw = base64.b64decode(b64)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(raw)
        return dest
    if ref.startswith(("http://", "https://")):
        _download(ref, dest, timeout=180)
        return dest
    raise ValueError("input_reference 既不是 data URL 也不是 http URL")


def _assert_comfy_reachable(timeout: float = 4.0) -> None:
    """3 秒内连不上就直接失败，避免用 300 秒的连接超时把任务挂住。"""
    import socket
    parts = urllib.parse.urlparse(COMFY)
    host, port = parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return
    except OSError as exc:
        raise RuntimeError(f"ComfyUI 不可达（{host}:{port}）：{exc}") from exc


def _upload_to_comfy(local_path: str) -> str:
    boundary = "----gw" + uuid.uuid4().hex
    name = os.path.basename(local_path)
    body = b"".join([
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\ntrue\r\n".encode(),
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{name}\"\r\n"
        f"Content-Type: image/png\r\n\r\n".encode(),
        open(local_path, "rb").read(),
        f"\r\n--{boundary}--\r\n".encode(),
    ])
    req = urllib.request.Request(
        f"{COMFY}/upload/image", data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    data = json.load(urllib.request.urlopen(req, timeout=300))
    sub = data.get("subfolder") or ""
    return f"{sub}/{data['name']}" if sub else data["name"]


def _graph_t2i(spec: dict, prompt: str, negative: str, w: int, h: int, seed: int) -> dict:
    return {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": spec["checkpoint"]}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["1", 1]}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["1", 1]}},
        "4": {"class_type": "EmptyLatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}},
        "5": {"class_type": "KSampler", "inputs": {
            "model": ["1", 0], "positive": ["2", 0], "negative": ["3", 0], "latent_image": ["4", 0],
            "seed": seed, "steps": spec.get("steps", 24), "cfg": spec.get("cfg", 7.0),
            "sampler_name": spec.get("sampler", "euler"), "scheduler": spec.get("scheduler", "normal"),
            "denoise": 1.0}},
        "6": {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": ["1", 2]}},
        "7": {"class_type": "SaveImage", "inputs": {"images": ["6", 0], "filename_prefix": f"gw/img_{seed}"}},
    }


def _graph_t2i_recipe(recipe: dict, prompt: str, negative: str, w: int, h: int, seed: int,
                      init_image: str | None = None, denoise: float = 0.62) -> dict:
    """按配方构建文生图/图生图：checkpoint -> (LoRA 链) -> 采样 -> 解码。

    传 init_image（ComfyUI 内的图片名）即为图生图：先用 VAE 编码成 latent，
    再以较低 denoise 重绘，从而保留参考图的面部、身材与服装结构。
    """
    base = recipe.get("base") or {}
    if base.get("type") != "checkpoint":
        raise ValueError(f"配方 {recipe['id']} 的底模类型暂不支持文生图：{base.get('type')}")
    sampling = recipe.get("sampling") or {}
    g: dict[str, dict] = {}
    counter = {"n": 0}

    def add(node: dict) -> str:
        counter["n"] += 1
        key = str(counter["n"])
        g[key] = node
        return key

    ckpt = add({"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": base["name"]}})
    model_ref, clip_ref, vae_ref = [ckpt, 0], [ckpt, 1], [ckpt, 2]
    if recipe.get("v_pred"):
        # v-pred 模型（NoobAI 等）必须显式声明采样方式，否则画面发灰发平
        ms = add({"class_type": "ModelSamplingDiscrete", "inputs": {
            "model": model_ref, "sampling": "v_prediction", "zsnr": True}})
        model_ref = [ms, 0]
    for lora in recipe.get("loras") or []:
        lk = add({"class_type": "LoraLoader", "inputs": {
            "model": model_ref, "clip": clip_ref, "lora_name": lora["name"],
            "strength_model": float(lora.get("strength", 1.0)),
            "strength_clip": float(lora.get("strength", 1.0))}})
        model_ref, clip_ref = [lk, 0], [lk, 1]
    pos = add({"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": clip_ref}})
    neg = add({"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": clip_ref}})
    if init_image:
        load = add({"class_type": "LoadImage", "inputs": {"image": init_image}})
        latent = add({"class_type": "VAEEncode", "inputs": {"pixels": [load, 0], "vae": vae_ref}})
        strength = float(denoise)
    else:
        latent = add({"class_type": "EmptyLatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}})
        strength = 1.0
    ks = add({"class_type": "KSampler", "inputs": {
        "model": model_ref, "positive": [pos, 0], "negative": [neg, 0], "latent_image": [latent, 0],
        "seed": seed, "steps": int(sampling.get("steps", 28)), "cfg": float(sampling.get("cfg", 6.0)),
        "sampler_name": sampling.get("sampler", "euler_ancestral"),
        "scheduler": sampling.get("scheduler", "normal"), "denoise": strength}})
    vd = add({"class_type": "VAEDecode", "inputs": {"samples": [ks, 0], "vae": vae_ref}})
    add({"class_type": "SaveImage", "inputs": {"images": [vd, 0], "filename_prefix": f"gw/img_{seed}"}})
    return g


def _graph_i2v(spec: dict, prompt: str, negative: str, image_name: str,
               w: int, h: int, length: int, seed: int) -> dict:
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": spec["high"], "weight_dtype": "default"}},
        "2": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": spec["lora_high"], "strength_model": 1}},
        "3": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["2", 0], "shift": 5}},
        "4": {"class_type": "UNETLoader", "inputs": {"unet_name": spec["low"], "weight_dtype": "default"}},
        "5": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["4", 0], "lora_name": spec["lora_low"], "strength_model": 1}},
        "6": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["5", 0], "shift": 5}},
        "7": {"class_type": "CLIPLoader", "inputs": {"clip_name": "umt5_xxl_fp8_e4m3fn_scaled.safetensors", "type": "wan", "device": "default"}},
        "8": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["7", 0]}},
        "9": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["7", 0]}},
        "10": {"class_type": "VAELoader", "inputs": {"vae_name": "wan_2.1_vae.safetensors"}},
        "11": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "12": {"class_type": "WanImageToVideo", "inputs": {
            "positive": ["8", 0], "negative": ["9", 0], "vae": ["10", 0],
            "width": w, "height": h, "length": length, "batch_size": 1, "start_image": ["11", 0]}},
        "13": {"class_type": "KSamplerAdvanced", "inputs": {
            "model": ["3", 0], "add_noise": "enable", "noise_seed": seed, "steps": 4, "cfg": 1,
            "sampler_name": "euler", "scheduler": "simple",
            "positive": ["12", 0], "negative": ["12", 1], "latent_image": ["12", 2],
            "start_at_step": 0, "end_at_step": 2, "return_with_leftover_noise": "enable"}},
        "14": {"class_type": "KSamplerAdvanced", "inputs": {
            "model": ["6", 0], "add_noise": "disable", "noise_seed": seed, "steps": 4, "cfg": 1,
            "sampler_name": "euler", "scheduler": "simple",
            "positive": ["12", 0], "negative": ["12", 1], "latent_image": ["13", 0],
            "start_at_step": 2, "end_at_step": 10000, "return_with_leftover_noise": "disable"}},
        "15": {"class_type": "VAEDecode", "inputs": {"samples": ["14", 0], "vae": ["10", 0]}},
        "16": {"class_type": "CreateVideo", "inputs": {"images": ["15", 0], "fps": FPS}},
        "17": {"class_type": "SaveVideo", "inputs": {"video": ["16", 0], "filename_prefix": f"gw/{seed}", "format": "auto"}},
    }


def _video_spec(model: str) -> dict:
    """把视频配方翻译成 i2v 图所需参数；无配方时回落到内置 MODELS。"""
    rec = _recipe_of(model)
    if not rec:
        spec = MODELS.get(model)
        if spec is None:
            raise ValueError(f"未知模型 {model!r}")
        return spec
    if rec.get("category") != "video":
        raise ValueError(f"配方 {model!r} 不是视频模型")
    base = rec.get("base") or {}
    if base.get("type") != "unet_pair":
        raise ValueError(f"配方 {model!r} 的底模类型暂不支持视频：{base.get('type')}")
    loras = rec.get("loras") or []
    pick = lambda stage: next((l["name"] for l in loras if l.get("stage") == stage), None)  # noqa: E731
    return {
        "kind": "i2v",
        "high": base["high"], "low": base["low"],
        "lora_high": pick("high") or "wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors",
        "lora_low": pick("low") or "wan2.2_i2v_lightx2v_4steps_lora_v1_low_noise.safetensors",
        "sampling": rec.get("sampling") or {},
    }


def _run(task_id: str, req: dict) -> None:
    t = TASKS[task_id]
    t["status"] = "queued"
    with GPU:                                  # 单卡串行
        t["status"] = "in_progress"
        try:
            model = (req.get("model") or "wan22-i2v").strip()
            spec = _video_spec(model)

            ref = None
            ir = req.get("input_reference")
            if isinstance(ir, dict):
                ref = ir.get("image_url") or ir.get("url")
            ref = ref or req.get("image_url") or req.get("first_frame_url")
            if not ref:
                raise ValueError("缺少首帧 input_reference.image_url")

            w, h = _parse_size(req.get("size"), req.get("aspect_ratio"))
            length = _frames(req.get("seconds") or req.get("duration"))
            seed = int(req.get("seed") or (int(time.time() * 1000) % 2_147_483_646))
            t["stage"] = "checking"
            _assert_comfy_reachable()
            local = _materialize_image(str(ref), task_id)
            t["stage"] = "uploading"
            name = _upload_to_comfy(local)
            graph = _graph_i2v(spec, req.get("prompt") or "", req.get("negative_prompt") or NEG_ZH,
                               name, w, h, length, seed)

            t["stage"] = "submitted"
            pid = _post_json(f"{COMFY}/prompt", {"prompt": graph, "client_id": "comfy-gateway"})["prompt_id"]
            t["prompt_id"] = pid
            t["stage"] = "running"

            deadline = time.time() + 4 * 3600
            while time.time() < deadline:
                time.sleep(3)
                entry = _get_json(f"{COMFY}/history/{pid}").get(pid)
                if not entry:
                    continue
                st = entry.get("status") or {}
                if st.get("status_str") == "error":
                    raise RuntimeError("ComfyUI 执行报错")
                if st.get("completed") is False:
                    continue
                file = None
                for out in (entry.get("outputs") or {}).values():
                    for key in ("videos", "gifs", "images"):
                        if out.get(key):
                            file = out[key][0]
                            break
                    if file:
                        break
                if not file:
                    raise RuntimeError("ComfyUI 未返回视频产物")
                qs = urllib.parse.urlencode({
                    "filename": file["filename"],
                    "subfolder": file.get("subfolder", ""),
                    "type": file.get("type", "output"),
                })
                _download(f"{COMFY}/view?{qs}", os.path.join(OUT, f"{task_id}.mp4"))
                t.update({"status": "completed", "stage": None,
                          "size": [w, h], "seconds": round(length / FPS, 2), "seed": seed})
                return
            raise RuntimeError("生成超时（>4h）")
        except Exception as exc:  # noqa: BLE001
            t.update({"status": "failed", "error": f"{type(exc).__name__}: {exc}"[:400]})


# ---------------- 路由 ----------------

def _auth(request: Request) -> None:
    if not API_TOKEN:
        return
    hdr = request.headers.get("authorization", "")
    if hdr.removeprefix("Bearer ").strip() != API_TOKEN:
        raise HTTPException(401, "invalid token")


NEG_IMG = ("nsfw, nude, naked, nipples, areola, topless, explicit, sexual, cleavage, underwear, lingerie, "
           "photo, photorealistic, realistic skin, 3d render, "
           "text, watermark, logo, signature, chinese characters, seal, stamp, red stamp, "
           "low quality, blurry, deformed, extra limbs, bad anatomy")


def _snap64(v: int) -> int:
    return max(512, min(2048, int(round(v / 64.0)) * 64))


def _run_and_fetch(graph: dict, timeout: int = 1800) -> dict:
    """提交图并等待产物，返回 outputs 里的第一个文件描述。"""
    pid = _post_json(f"{COMFY}/prompt", {"prompt": graph, "client_id": "comfy-gateway"})["prompt_id"]
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(2)
        entry = _get_json(f"{COMFY}/history/{pid}").get(pid)
        if not entry:
            continue
        st = entry.get("status") or {}
        if st.get("status_str") == "error":
            raise RuntimeError("ComfyUI 执行报错")
        if st.get("completed") is False:
            continue
        for out in (entry.get("outputs") or {}).values():
            for key in ("images", "videos", "gifs"):
                if out.get(key):
                    return out[key][0]
        raise RuntimeError("ComfyUI 未返回产物")
    raise RuntimeError("生成超时")


def _image_generation_common(body: dict, *, init_image: str | None = None) -> dict:
    """文生图与图生图共用的执行体：配方 + 采样 + 同步返回 b64。"""
    model = (body.get("model") or "").strip()
    recipe = _recipe_of(model)
    if recipe is None:
        first = next((r for r in RECIPES.values() if r.get("category") == "image"), None)
        if first is None:
            raise HTTPException(400, "没有可用的图片配方")
        recipe, model = first, first["id"]
    if recipe.get("category") != "image":
        raise HTTPException(400, f"配方 {model!r} 不是图片模型")
    w, h = _parse_size(body.get("size"), body.get("aspect_ratio"))
    w, h = _snap64(w), _snap64(h)
    seed = int(body.get("seed") or (int(time.time() * 1000) % 2_147_483_646))
    denoise = float(body.get("denoise") or body.get("image_strength") or 0.62)
    with GPU:
        _assert_comfy_reachable()
        prompt = (recipe.get("prompt_prefix") or "") + (body.get("prompt") or "")
        neg = body.get("negative_prompt") or recipe.get("negative") or NEG_IMG
        graph = _graph_t2i_recipe(recipe, prompt, neg, w, h, seed,
                                  init_image=init_image, denoise=denoise)
        file = _run_and_fetch(graph)
        qs = urllib.parse.urlencode({
            "filename": file["filename"], "subfolder": file.get("subfolder", ""),
            "type": file.get("type", "output"),
        })
        raw = urllib.request.urlopen(f"{COMFY}/view?{qs}", timeout=120).read()
    return {"created": int(time.time()),
            "data": [{"b64_json": base64.b64encode(raw).decode("ascii"), "size": [w, h]}]}


@app.post("/v1/images/edits")
def edit_image(request: Request, body: dict = Body(...)):
    """OpenAI Images Edits 兼容：有参考图就走图生图（Jellyfish 带参考时打这个地址）。"""
    _auth(request)
    refs = body.get("images") or body.get("image") or []
    if isinstance(refs, dict):
        refs = [refs]
    first = None
    for item in refs:
        candidate = item.get("image_url") if isinstance(item, dict) else item
        if isinstance(candidate, str) and candidate.strip():
            first = candidate.strip()
            break
    if not first:
        raise HTTPException(400, "images/edits 需要至少一张参考图")
    local = _materialize_image(first, f"edit_{int(time.time() * 1000)}")
    with GPU:
        _assert_comfy_reachable()
        name = _upload_to_comfy(local)
    return _image_generation_common(body, init_image=name)


@app.post("/v1/images/generations")
def create_image(request: Request, body: dict = Body(...)):
    """OpenAI Images 兼容（同步返回）。带 init_image 时走图生图，否则文生图。"""
    _auth(request)
    init = body.get("init_image") or body.get("image")
    init_name = None
    if isinstance(init, str) and init.strip():
        local = _materialize_image(init, f"gen_{int(time.time() * 1000)}")
        with GPU:
            _assert_comfy_reachable()
            init_name = _upload_to_comfy(local)
    return _image_generation_common(body, init_image=init_name)


@app.get("/health")
def health():
    comfy_ok = False
    try:
        _get_json(f"{COMFY}/system_stats", timeout=8)
        comfy_ok = True
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "comfy": COMFY, "comfy_ok": comfy_ok, "public": PUBLIC,
            "models": list(MODELS), "tasks": len(TASKS)}


def _describe_recipe(r: dict) -> str:
    """给前端模型卡片看的一行说明：底模 + LoRA + 采样。"""
    b = r.get("base") or {}
    base = b.get("name") or b.get("high") or "?"
    base = base.replace(".safetensors", "")
    parts = [f"底模 {base}"]
    loras = r.get("loras") or []
    if loras:
        parts.append("LoRA " + " + ".join(
            f"{str(l.get('name','')).replace('.safetensors','')}({l.get('strength', 1.0)})" for l in loras))
    s = r.get("sampling") or {}
    if s.get("steps"):
        parts.append(f"{s['steps']} 步 / CFG {s.get('cfg', '-')}")
    return " · ".join(parts)


@app.get("/v1/models")
def list_models():
    items = []
    for pid, r in RECIPES.items():
        cat = r.get("category", "image")
        items.append({
            "id": pid, "object": "model", "owned_by": "local-comfyui",
            "domain": "VideoGeneration" if cat == "video" else "ImageGeneration",
            "capabilities": [cat], "output_modalities": [cat],
            "kind": cat, "label": r.get("label", pid),
            "base": (r.get("base") or {}).get("name") or (r.get("base") or {}).get("high"),
            "loras": [l.get("name") for l in (r.get("loras") or [])],
            "description": _describe_recipe(r),
        })
    return {"object": "list", "data": items}


@app.post("/v1/reload")
def reload_recipes():
    load_recipes()
    return {"ok": True, "count": len(RECIPES), "ids": list(RECIPES)}


@app.get("/v1/inventory")
def inventory(include_metadata: bool = False):
    """列出 ComfyUI 里全部底模 / UNET / LoRA，并标注族、兼容底模、被哪些配方引用。"""
    out = {"families": {}, "bases": [], "loras": [], "unused_loras": []}
    try:
        ck = _get_json(f"{COMFY}/object_info/CheckpointLoaderSimple")["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"][0]
        un = _get_json(f"{COMFY}/object_info/UNETLoader")["UNETLoader"]["input"]["required"]["unet_name"][0]
        lo = _get_json(f"{COMFY}/object_info/LoraLoader")["LoraLoader"]["input"]["required"]["lora_name"][0]
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"读取 ComfyUI 模型清单失败：{exc}")
    used_bases, used_loras = set(), set()
    for r in RECIPES.values():
        b = r.get("base") or {}
        for key in ("name", "high", "low"):
            if b.get(key):
                used_bases.add(b[key])
        for l in (r.get("loras") or []):
            used_loras.add(l.get("name"))
    for name in ck:
        fam = _family(name)
        out["bases"].append({"name": name, "loader": "CheckpointLoaderSimple", "family": fam,
                             "used_by": [k for k, r in RECIPES.items() if (r.get("base") or {}).get("name") == name]})
    for name in un:
        fam = _family(name)
        out["bases"].append({"name": name, "loader": "UNETLoader", "family": fam,
                             "used_by": [k for k, r in RECIPES.items()
                                         if name in ((r.get("base") or {}).get("high"), (r.get("base") or {}).get("low"))]})
    for name in lo:
        fam = _family(name)
        out["loras"].append({"name": name, "family": fam,
                             "compatible_bases": sorted(COMPAT.get(fam, set())),
                             "used_by": sorted(k for k, r in RECIPES.items()
                                               if name in [l.get("name") for l in (r.get("loras") or [])])})
        if name not in used_loras:
            out["unused_loras"].append(name)
    out["counts"] = {"bases": len(out["bases"]), "loras": len(out["loras"]), "unused_loras": len(out["unused_loras"])}
    return out


@app.post("/v1/videos")
def create_video(request: Request, body: dict = Body(...)):
    _auth(request)
    task_id = "v" + uuid.uuid4().hex[:16]
    with TASKS_LOCK:
        TASKS[task_id] = {"id": task_id, "status": "queued", "stage": "received",
                          "created": time.time(), "request": {
                              "model": body.get("model"), "prompt": body.get("prompt"),
                              "size": body.get("size"), "seconds": body.get("seconds"),
                          }}
    threading.Thread(target=_run, args=(task_id, body), daemon=True).start()
    return {"id": task_id, "object": "video", "status": "queued",
            "created_at": int(time.time())}


@app.get("/v1/videos/{task_id}")
def get_video(task_id: str, request: Request):
    _auth(request)
    t = TASKS.get(task_id)
    if not t:
        raise HTTPException(404, "task not found")
    out = {"id": task_id, "object": "video", "status": t["status"]}
    if t.get("stage"):
        out["stage"] = t["stage"]
    if t.get("error"):
        out["error"] = t["error"]
    if t["status"] == "completed":
        out["size"] = t.get("size")
        out["seconds"] = t.get("seconds")
        out["content"] = {"video_url": f"{PUBLIC}/v1/videos/{task_id}/content"}
    return out


@app.get("/v1/videos/{task_id}/content")
def get_content(task_id: str, request: Request):
    _auth(request)
    t = TASKS.get(task_id)
    if not t or t["status"] != "completed":
        raise HTTPException(409, "video not ready")
    path = os.path.join(OUT, f"{task_id}.mp4")
    if not os.path.exists(path):
        raise HTTPException(404, "file missing")
    return FileResponse(path, media_type="video/mp4", filename=f"{task_id}.mp4")


@app.get("/files/{name}")
def get_file(name: str):
    path = os.path.join(OUT, os.path.basename(name))
    if not os.path.exists(path):
        raise HTTPException(404, "file not found")
    return FileResponse(path, media_type="video/mp4")


@app.exception_handler(ValueError)
def _value_error(_: Request, exc: ValueError):
    return JSONResponse(status_code=400, content={"error": str(exc)})
