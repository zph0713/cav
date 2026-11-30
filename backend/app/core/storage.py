"""统一的对象存储封装：支持 S3 兼容后端与本地文件系统后端。

设计目标：
- 对外保持同一组函数（upload/download/get_file_info/list_files_page/delete_file/init_storage）；
- 通过 settings.storage_backend 选择 "s3"（默认，boto3）或 "local"（NAS 本地目录，零依赖）；
- 异步环境下不阻塞事件循环：阻塞 IO 一律丢到线程池。

本地后端说明：
- 文件落在 settings.file_root（例如 /data/files）下，key 直接映射为相对路径；
- 对外 URL 由 settings.file_public_base_url 拼接（nginx 或静态服务直接吐该目录）；
- 分页游标是对「上一个 key」的 base64，语义上仍是不透明游标。
"""

from __future__ import annotations

import base64
import hashlib
import mimetypes
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import urlparse

try:  # 优先用 anyio（FastAPI 自带），缺失时退回 asyncio
    from anyio import to_thread as _to_thread
except Exception:  # noqa: BLE001
    import asyncio

    class _ToThread:  # type: ignore[no-redef]
        @staticmethod
        async def run_sync(func, *args, **kwargs):
            return await asyncio.to_thread(func, *args, **kwargs)

    _to_thread = _ToThread()  # type: ignore[assignment]

from app.config import settings


@dataclass
class StoredFileInfo:
    """文件基础信息（供调用方在路由层自行封装为 Pydantic schema）。"""

    key: str
    url: str
    size: int | None = None
    content_type: str | None = None
    etag: str | None = None
    extra: dict[str, Any] | None = None


# ---------------- 后端选择 ----------------

def _backend() -> str:
    value = (getattr(settings, "storage_backend", "s3") or "s3").strip().lower()
    if value not in {"s3", "local"}:
        raise RuntimeError(f"未知 storage_backend: {value!r}")
    return value


def _is_local() -> bool:
    return _backend() == "local"


# ---------------- 通用 ----------------

def _normalize_key(key: str) -> str:
    key = key.lstrip("/")
    base = (getattr(settings, "s3_base_path", "") or "").strip().strip("/")
    if base:
        return f"{base}/{key}"
    return key


def _build_public_url(key: str) -> str:
    key = _normalize_key(key)
    if _is_local():
        base = (getattr(settings, "file_public_base_url", None) or "").rstrip("/")
        if not base:
            raise RuntimeError("本地存储未配置：缺少 file_public_base_url")
        return f"{base}/{key}"
    if settings.s3_public_base_url:
        base = settings.s3_public_base_url.rstrip("/")
        return f"{base}/{key}"
    if not settings.s3_bucket_name:
        raise RuntimeError("S3 未配置：缺少 s3_bucket_name")
    endpoint = settings.s3_endpoint_url.rstrip("/") if settings.s3_endpoint_url else ""
    if endpoint:
        return f"{endpoint}/{settings.s3_bucket_name}/{key}"
    return f"/{settings.s3_bucket_name}/{key}"


# ---------------- 本地文件后端 ----------------

def _file_root() -> Path:
    root = getattr(settings, "file_root", None)
    if not root:
        raise RuntimeError("本地存储未配置：缺少 file_root")
    return Path(root).expanduser().resolve()


def _local_path(key: str) -> Path:
    """key -> 绝对路径；拒绝越权（../ 穿越）与绝对路径。"""
    root = _file_root()
    s3_key = _normalize_key(key)
    if s3_key.startswith("/") or ".." in Path(s3_key).parts:
        raise ValueError("storage key 非法")
    path = (root / s3_key).resolve()
    if path != root and root not in path.parents:
        raise ValueError("storage key 越界")
    return path



def _missing_object(key: str):
    """本地后端缺对象时抛 S3 语义的 ClientError(404)。

    上层（media_execution / studio.files / video_frames 等）统一用
    `except ClientError` 判定"对象尚不存在"，本地后端必须保持同一语义，
    否则会出现 FileNotFoundError 穿透导致的误判。
    """
    from botocore.exceptions import ClientError
    raise ClientError(
        {"Error": {"Code": "404", "Message": f"NoSuchKey: {key}"}},
        "HeadObject",
    )


def _local_etag(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return f'"{h.hexdigest()}"'


def _local_init() -> None:
    _file_root().mkdir(parents=True, exist_ok=True)


def _local_upload(key: str, data: bytes | BinaryIO, content_type: str | None) -> StoredFileInfo:
    path = _local_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".upload-")
    try:
        with os.fdopen(fd, "wb") as out:
            if isinstance(data, (bytes, bytearray)):
                out.write(data)
            else:
                shutil.copyfileobj(data, out, length=1 << 20)
        os.replace(tmp, path)          # 原子落盘
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    size = path.stat().st_size
    return StoredFileInfo(
        key=_normalize_key(key), url=_build_public_url(key), size=size,
        content_type=content_type or mimetypes.guess_type(path.name)[0],
        etag=_local_etag(path),
    )


def _local_download(key: str, max_bytes: int | None) -> bytes:
    path = _local_path(key)
    if not path.is_file():
        _missing_object(key)
    with open(path, "rb") as f:
        return f.read(max_bytes) if max_bytes is not None else f.read()


def _local_info(key: str) -> StoredFileInfo:
    path = _local_path(key)
    if not path.is_file():
        _missing_object(key)
    st = path.stat()
    return StoredFileInfo(
        key=_normalize_key(key), url=_build_public_url(key), size=st.st_size,
        content_type=mimetypes.guess_type(path.name)[0], etag=_local_etag(path),
        extra={"LastModified": st.st_mtime},
    )


def _local_list(prefix: str, cursor: str | None, limit: int) -> tuple[list[StoredFileInfo], str | None]:
    root = _file_root()
    normalized_prefix = _normalize_key(prefix)
    base_dir = root / normalized_prefix if normalized_prefix else root
    start_after = None
    if cursor:
        try:
            start_after = base64.urlsafe_b64decode(cursor.encode()).decode()
        except Exception as exc:  # noqa: BLE001
            raise ValueError("storage cursor 无效") from exc

    keys: list[str] = []
    if base_dir.exists():
        walk_root = base_dir if base_dir.is_dir() else base_dir.parent
        for dirpath, _dirnames, filenames in os.walk(walk_root):
            for name in filenames:
                full = Path(dirpath) / name
                rel = full.relative_to(root).as_posix()
                if not rel.startswith(normalized_prefix):
                    continue
                if name.startswith(".upload-"):
                    continue
                keys.append(rel)
    keys.sort()

    if start_after:
        keys = [k for k in keys if k > start_after]
    page = keys[:limit]
    results = []
    for rel in page:
        st = (root / rel).stat()
        base = (getattr(settings, "s3_base_path", "") or "").strip().strip("/")
        logical = rel[len(base) + 1:] if base and rel.startswith(base + "/") else rel
        results.append(StoredFileInfo(
            key=logical, url=_build_public_url(logical), size=st.st_size,
            content_type=mimetypes.guess_type(rel)[0], etag=None,
            extra={"LastModified": st.st_mtime},
        ))
    next_cursor = None
    if len(keys) > limit and page:
        next_cursor = base64.urlsafe_b64encode(page[-1].encode()).decode()
    return results, next_cursor


def _local_delete(key: str) -> None:
    path = _local_path(key)
    if path.is_file():
        path.unlink()


# ---------------- S3 后端 ----------------

def _resolve_s3_addressing_style() -> str:
    """为本地 MinIO 与云端 S3 端点选择兼容的 bucket 寻址方式。"""
    configured = settings.s3_addressing_style
    if configured != "auto":
        return configured

    endpoint = settings.s3_endpoint_url or ""
    hostname = urlparse(endpoint).hostname
    if hostname in {"localhost", "127.0.0.1", "::1"}:
        return "path"
    return "virtual"


def _build_s3_client():
    """仅在 s3 后端下导入 boto3，local 模式不需要该依赖。"""
    import boto3
    from botocore.client import Config as BotoConfig

    if not settings.s3_bucket_name:
        raise RuntimeError("S3 未配置：请在配置中设置 s3_bucket_name 等必要字段")

    return boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint_url,
        region_name=settings.s3_region_name,
        aws_access_key_id=settings.s3_access_key_id,
        aws_secret_access_key=settings.s3_secret_access_key,
        config=BotoConfig(s3={"addressing_style": _resolve_s3_addressing_style()}),
    )


def init_storage() -> None:
    """初始化存储：local 建目录；s3 确保 bucket 存在。"""
    if _is_local():
        _local_init()
        return

    from botocore.exceptions import ClientError

    client = _build_s3_client()
    bucket = settings.s3_bucket_name
    if not bucket:
        raise RuntimeError("S3 未配置：缺少 s3_bucket_name")

    try:
        client.head_bucket(Bucket=bucket)
        return
    except ClientError as e:
        code = str(e.response.get("Error", {}).get("Code", ""))
        if code not in {"404", "NoSuchBucket", "NotFound"}:
            raise

    params: dict[str, Any] = {"Bucket": bucket}
    region = settings.s3_region_name
    if region and region != "us-east-1":
        params["CreateBucketConfiguration"] = {"LocationConstraint": region}

    try:
        client.create_bucket(**params)
    except ClientError as e:
        code = str(e.response.get("Error", {}).get("Code", ""))
        if code in {"BucketAlreadyOwnedByYou", "BucketAlreadyExists"}:
            return
        raise

    client.head_bucket(Bucket=bucket)


async def upload_file(
    *,
    key: str,
    data: bytes | BinaryIO,
    content_type: str | None = None,
    extra_args: dict[str, Any] | None = None,
) -> StoredFileInfo:
    """上传文件（local 原子落盘 / s3 put_object）。"""
    if _is_local():
        return await _to_thread.run_sync(_local_upload, key, data, content_type)

    client = _build_s3_client()
    bucket = settings.s3_bucket_name
    if bucket is None:
        raise RuntimeError("S3 未配置：缺少 s3_bucket_name")

    s3_key = _normalize_key(key)
    extra = extra_args.copy() if extra_args else {}
    if content_type and "ContentType" not in extra:
        extra["ContentType"] = content_type

    def _upload():
        if isinstance(data, (bytes, bytearray)):
            return client.put_object(Bucket=bucket, Key=s3_key, Body=data, **extra)
        return client.upload_fileobj(data, bucket, s3_key, ExtraArgs=extra)  # type: ignore[arg-type]

    result = await _to_thread.run_sync(_upload)
    etag = result.get("ETag") if isinstance(result, dict) else None
    return StoredFileInfo(key=s3_key, url=_build_public_url(key), etag=etag)


async def download_file(*, key: str, max_bytes: int | None = None) -> bytes:
    """读取整个对象，或只读取调用方指定的字节数。"""
    if _is_local():
        return await _to_thread.run_sync(_local_download, key, max_bytes)

    client = _build_s3_client()
    bucket = settings.s3_bucket_name
    if bucket is None:
        raise RuntimeError("S3 未配置：缺少 s3_bucket_name")

    s3_key = _normalize_key(key)

    def _download() -> bytes:
        obj = client.get_object(Bucket=bucket, Key=s3_key)
        body = obj["Body"]
        if max_bytes is None:
            return body.read()
        try:
            return body.read(max_bytes)
        finally:
            body.close()

    return await _to_thread.run_sync(_download)


async def get_file_info(*, key: str) -> StoredFileInfo:
    """获取文件元信息（不下载内容）。"""
    if _is_local():
        return await _to_thread.run_sync(_local_info, key)

    client = _build_s3_client()
    bucket = settings.s3_bucket_name
    if bucket is None:
        raise RuntimeError("S3 未配置：缺少 s3_bucket_name")

    s3_key = _normalize_key(key)

    def _head() -> dict[str, Any]:
        return client.head_object(Bucket=bucket, Key=s3_key)  # type: ignore[no-any-return]

    meta = await _to_thread.run_sync(_head)
    return StoredFileInfo(
        key=s3_key,
        url=_build_public_url(key),
        size=int(meta.get("ContentLength") or 0),
        content_type=meta.get("ContentType"),
        etag=meta.get("ETag"),
        extra={k: v for k, v in meta.items() if k not in {"ContentLength", "ContentType", "ETag"}},
    )


async def list_files_page(
    *, prefix: str, cursor: str | None = None, limit: int = 100,
) -> tuple[list[StoredFileInfo], str | None]:
    """分页列出逻辑 key；返回值可直接交给下载或删除方法。"""
    if not 1 <= limit <= 1000:
        raise ValueError("object page limit must be between 1 and 1000")

    if _is_local():
        return await _to_thread.run_sync(_local_list, prefix, cursor, limit)

    client = _build_s3_client()
    bucket = settings.s3_bucket_name
    base = settings.s3_base_path.strip().strip("/")
    normalized_prefix = _normalize_key(prefix)

    def _list() -> dict[str, Any]:
        params = dict(Bucket=bucket, Prefix=normalized_prefix, MaxKeys=limit)
        if cursor:
            params["ContinuationToken"] = cursor
        return client.list_objects_v2(**params)

    response = await _to_thread.run_sync(_list)
    results = []
    for item in response.get("Contents", []):
        key = item["Key"]
        if not key.startswith(normalized_prefix):
            raise ValueError("storage returned an object outside requested prefix")
        logical_key = key[len(base) + 1:] if base else key
        results.append(StoredFileInfo(
            key=logical_key, url=_build_public_url(logical_key), size=int(item.get("Size") or 0),
            extra={"LastModified": item.get("LastModified")},
        ))
    next_cursor = response.get("NextContinuationToken") if response.get("IsTruncated") else None
    if response.get("IsTruncated") and not next_cursor:
        raise ValueError("storage pagination cursor missing")
    return results, next_cursor


async def delete_file(*, key: str) -> None:
    """删除文件（缺失视为已删除）。"""
    if _is_local():
        await _to_thread.run_sync(_local_delete, key)
        return

    client = _build_s3_client()
    bucket = settings.s3_bucket_name
    if bucket is None:
        raise RuntimeError("S3 未配置：缺少 s3_bucket_name")

    s3_key = _normalize_key(key)

    def _delete() -> None:
        client.delete_object(Bucket=bucket, Key=s3_key)

    await _to_thread.run_sync(_delete)
