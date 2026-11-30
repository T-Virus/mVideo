"""图库视频素材检索与入库服务。

只访问 Pexels / Pixabay / Coverr 官方 API，不抓取搜索引擎或无授权站点。
所有网络调用都必须经过 CostGuard 的 network_asset 闸门，来源信息留存在本地索引。
"""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests

from PetAI.services.cost_service import MissingCredentialError
from PetAI.services.local_asset_service import LocalAssetService
from PetAI.utils.safe_log import get_logger

logger = get_logger("stock")

PROVIDERS = ("pexels", "pixabay", "coverr")
KINDS = ("video",)
LICENSES = {
    "pexels": "Pexels License (https://www.pexels.com/license/)",
    "pixabay": "Pixabay License (https://pixabay.com/service/license/)",
    "coverr": "Coverr License (https://coverr.co/license)",
}
KEY_ENVS = {
    "pexels": "PETAI_PEXELS_API_KEY",
    "pixabay": "PETAI_PIXABAY_API_KEY",
    "coverr": "PETAI_COVERR_API_KEY",
}
USER_AGENT = "PetAI-Content-Factory/1.0 (+local application)"
CHUNK_SIZE = 64 * 1024
PLACEHOLDERS = {"", "changeme", "placeholder", "none", "todo"}


class StockAssetError(RuntimeError):
    """图库检索或下载失败。"""


class StockAssetService:
    def __init__(self, config: Any, guard: Any, assets: LocalAssetService) -> None:
        self.config = config
        self.guard = guard
        self.assets = assets

    # ---------- 闸门与凭据 ----------
    def _credential(self, provider: str) -> str:
        self.assets.assert_network_asset_allowed(
            license_info=LICENSES.get(provider, "需用户自行确认授权")
        )
        env_name = KEY_ENVS.get(provider, "")
        value = (
            os.environ.get(env_name, "")
            or self.config.env_value(env_name)
            if env_name
            else ""
        )
        value = str(value or "").strip().strip('"').strip("'")
        if not value or value.lower() in PLACEHOLDERS or "your_" in value.lower():
            raise MissingCredentialError(
                f"图库 [{provider}] 需要 API Key。请在 .env 设置 {env_name} "
                f"或设置同名环境变量；绝不写入配置文件或日志。"
            )
        return value

    @staticmethod
    def _validate(provider: str, kind: str) -> tuple[str, str]:
        provider, kind = provider.strip().lower(), kind.strip().lower()
        if provider not in PROVIDERS:
            raise ValueError(f"不支持的图库: {provider}（可选: {', '.join(PROVIDERS)}）")
        if kind not in KINDS:
            raise ValueError(f"不支持的素材类型: {kind}（可选: {', '.join(KINDS)}）")
        if provider == "coverr" and kind != "video":
            raise ValueError("Coverr 仅提供视频素材。")
        return provider, kind

    # ---------- HTTP ----------
    @staticmethod
    def _check_url(url: str) -> str:
        parsed = urlsplit(str(url or ""))
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise StockAssetError("素材地址不是有效的 http(s) URL，已拒绝下载。")
        return str(url)

    def _json(self, url: str, params: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        try:
            response = requests.get(url, params=params, headers=headers, timeout=(15, 60))
        except requests.RequestException as exc:
            raise StockAssetError(f"图库请求失败: {type(exc).__name__}") from exc
        if response.status_code == 429:
            raise StockAssetError("图库 API 触发限流，请稍后重试。")
        if response.status_code in (401, 403):
            raise StockAssetError("图库 API Key 无效或权限不足。")
        if response.status_code >= 400:
            raise StockAssetError(f"图库 API 返回 HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError as exc:
            raise StockAssetError("图库 API 返回了非 JSON 内容。") from exc
        return data if isinstance(data, dict) else {}

    # ---------- 检索 ----------
    def search(
        self,
        query: str,
        kind: str = "video",
        provider: str = "pexels",
        limit: int | None = None,
        orientation: str | None = None,
    ) -> list[dict[str, Any]]:
        """检索图库视频，返回可用于 import_result 的标准化结果。"""
        provider, kind = self._validate(provider, kind)
        key = self._credential(provider)
        query = str(query or "").strip()
        if not query:
            raise ValueError("素材搜索词不能为空。")
        limit = max(1, min(30, int(limit or self.config.get("network_asset", "per_page", 15) or 15)))
        orientation = str(
            orientation or self.config.get("network_asset", "orientation", "portrait") or "portrait"
        ).lower()
        if provider == "pexels":
            items = self._pexels_videos(query, key, orientation, limit)
        elif provider == "pixabay":
            items = self._pixabay_videos(query, key, orientation, limit)
        else:
            items = self._coverr_videos(query, key, orientation, limit)
        return items[:limit]

    @staticmethod
    def _matches_orientation(width: Any, height: Any, orientation: str) -> bool:
        if orientation == "square":
            return True
        try:
            w, h = int(width), int(height)
        except (TypeError, ValueError):
            return False
        if w <= 0 or h <= 0:
            return False
        return (h > w) if orientation == "portrait" else (w > h)

    @classmethod
    def _pick_file(cls, files: list[dict[str, Any]], orientation: str) -> dict[str, Any] | None:
        candidates = []
        for item in files:
            if not isinstance(item, dict) or not item.get("url") and not item.get("link"):
                continue
            if not cls._matches_orientation(item.get("width"), item.get("height"), orientation):
                continue
            area = int(item.get("width") or 0) * int(item.get("height") or 0)
            candidates.append((area, item))
        if not candidates:
            return None
        return min(candidates, key=lambda pair: pair[0])[1]

    @staticmethod
    def _normalize(
        *,
        provider: str,
        kind: str,
        remote_id: Any,
        title: str,
        page_url: str,
        download_url: str,
        width: Any,
        height: Any,
        duration: Any,
        creator: str,
    ) -> dict[str, Any]:
        return {
            "provider": provider,
            "kind": kind,
            "remote_id": str(remote_id) if remote_id is not None else "",
            "title": str(title or "").strip(),
            "page_url": str(page_url or ""),
            "download_url": str(download_url or ""),
            "width": int(width or 0),
            "height": int(height or 0),
            "duration": int(duration or 0),
            "creator": str(creator or "").strip(),
            "license": LICENSES[provider],
        }

    def _pexels_videos(self, query: str, key: str, orientation: str, limit: int) -> list[dict[str, Any]]:
        params = {"query": query, "per_page": min(limit, 30)}
        if orientation != "square":
            params["orientation"] = orientation
        data = self._json(
            "https://api.pexels.com/videos/search",
            params,
            {"Authorization": key, "User-Agent": USER_AGENT},
        )
        result: list[dict[str, Any]] = []
        for video in data.get("videos", []) or []:
            if not isinstance(video, dict):
                continue
            file = self._pick_file(list(video.get("video_files") or []), orientation)
            if not file:
                continue
            user = video.get("user") if isinstance(video.get("user"), dict) else {}
            result.append(self._normalize(
                provider="pexels", kind="video", remote_id=video.get("id"),
                title=str(video.get("url") or ""),
                page_url=str(video.get("url") or ""),
                download_url=str(file.get("link") or file.get("url") or ""),
                width=file.get("width"), height=file.get("height"),
                duration=video.get("duration"),
                creator=str(user.get("name") or ""),
            ))
        return result

    def _pixabay_videos(self, query: str, key: str, orientation: str, limit: int) -> list[dict[str, Any]]:
        params = {"key": key, "q": query, "video_type": "all", "per_page": min(limit, 30)}
        data = self._json("https://pixabay.com/api/videos/", params, {"User-Agent": USER_AGENT})
        result: list[dict[str, Any]] = []
        for hit in data.get("hits", []) or []:
            if not isinstance(hit, dict) or not isinstance(hit.get("videos"), dict):
                continue
            file = self._pick_file(list(hit["videos"].values()), orientation)
            if not file:
                continue
            result.append(self._normalize(
                provider="pixabay", kind="video", remote_id=hit.get("id"),
                title=str(hit.get("tags") or ""),
                page_url=str(hit.get("pageURL") or ""),
                download_url=str(file.get("url") or ""),
                width=file.get("width"), height=file.get("height"),
                duration=hit.get("duration"), creator=str(hit.get("user") or ""),
            ))
        return result

    def _coverr_videos(self, query: str, key: str, orientation: str, limit: int) -> list[dict[str, Any]]:
        params = {"query": query, "page_size": min(limit, 30), "urls": "true", "sort": "popular"}
        if orientation == "portrait":
            params["filter"] = "is_vertical:true"
        elif orientation == "landscape":
            params["filter"] = "is_vertical:false"
        data = self._json(
            "https://api.coverr.co/videos",
            params,
            {"Authorization": f"Bearer {key}", "User-Agent": USER_AGENT},
        )
        result: list[dict[str, Any]] = []
        for hit in data.get("hits", []) or []:
            if not isinstance(hit, dict) or not hit.get("id"):
                continue
            urls = hit.get("urls") if isinstance(hit.get("urls"), dict) else {}
            download_url = str(urls.get("mp4_download") or "")
            if not download_url:
                continue
            vertical = hit.get("is_vertical")
            width, height = hit.get("max_width"), hit.get("max_height")
            if orientation == "portrait" and vertical is False:
                continue
            if orientation == "landscape" and vertical is True:
                continue
            if vertical is None and not self._matches_orientation(width, height, orientation):
                continue
            try:
                duration = int(float(hit.get("duration") or 0))
            except (TypeError, ValueError):
                duration = 0
            creator = hit.get("creator") or hit.get("author") or ""
            if isinstance(creator, dict):
                creator = creator.get("name") or creator.get("username") or ""
            result.append(self._normalize(
                provider="coverr", kind="video", remote_id=hit.get("id"),
                title=str(hit.get("title") or hit.get("tags") or ""),
                page_url=str(hit.get("canonical_url") or hit.get("url") or ""),
                download_url=download_url,
                width=width, height=height, duration=duration,
                creator=str(creator),
            ))
        return result

    # ---------- 下载入库 ----------
    @staticmethod
    def _suffix(result: dict[str, Any]) -> str:
        path = urlsplit(str(result.get("download_url") or "")).path.lower()
        for ext in (".mp4", ".mov", ".webm"):
            if path.endswith(ext):
                return ext
        return ".mp4"

    def import_result(
        self,
        result: dict[str, Any],
        category: str,
        tags: list[str] | None = None,
        search_term: str = "",
    ) -> dict[str, Any]:
        """下载单个结果并入库；授权信息必填，原件不覆盖。"""
        provider = str(result.get("provider") or "").lower()
        if provider not in PROVIDERS:
            raise ValueError(f"素材记录缺少合法 provider: {provider}")
        license_info = str(result.get("license") or LICENSES[provider])
        self.assets.assert_network_asset_allowed(license_info=license_info)
        url = self._check_url(str(result.get("download_url") or ""))
        max_bytes = int(self.config.get("network_asset", "max_download_mb", 200) or 200) * 1024 * 1024
        suffix = self._suffix(result)
        tmp_path = Path(tempfile.NamedTemporaryFile(delete=False, suffix=suffix).name)
        total = 0
        try:
            with requests.get(
                url, stream=True, timeout=(15, 120), headers={"User-Agent": USER_AGENT}
            ) as response:
                if response.status_code >= 400:
                    raise StockAssetError(f"素材下载失败: HTTP {response.status_code}")
                declared = response.headers.get("Content-Length")
                if declared and declared.isdigit() and int(declared) > max_bytes:
                    raise StockAssetError("素材体积超过配置上限，已拒绝下载。")
                with tmp_path.open("wb") as handle:
                    for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            raise StockAssetError("素材体积超过配置上限，已中止下载。")
                        handle.write(chunk)
            if total == 0:
                raise StockAssetError("素材下载结果为空。")
            import_tags = list(tags or [])
            for key in ("remote_id", "provider", "creator"):
                value = str(result.get(key) or "").strip()
                if value and value not in import_tags:
                    import_tags.append(f"{key}:{re.sub(r'[^A-Za-z0-9._-]', '_', value)}")
            extra = {
                "provider": provider,
                "license": license_info,
                "source_page": str(result.get("page_url") or ""),
                "remote_id": str(result.get("remote_id") or ""),
                "creator": str(result.get("creator") or ""),
                "search_term": str(search_term or result.get("title") or ""),
                "width": int(result.get("width") or 0),
                "height": int(result.get("height") or 0),
            }
            asset = self.assets.upload(
                tmp_path,
                category=category,
                tags=import_tags,
                license_info=license_info,
                source=f"stock-{provider}",
                extra=extra,
            )
            logger.info(
                "图库素材已入库 provider=%s kind=%s bytes=%d asset=%s",
                provider, result.get("kind"), total, asset.get("asset_id"),
            )
            return asset
        except requests.RequestException as exc:
            raise StockAssetError(f"素材下载失败: {type(exc).__name__}") from exc
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    def find_and_import(
        self,
        query: str,
        kind: str = "video",
        count: int = 3,
        provider: str = "pexels",
        category: str = "video",
        tags: list[str] | None = None,
        orientation: str | None = None,
    ) -> list[dict[str, Any]]:
        """搜索并导入前 N 个素材；单个下载失败只记警告，不中断整批。"""
        results = self.search(query, kind=kind, provider=provider, limit=count, orientation=orientation)
        imported: list[dict[str, Any]] = []
        for result in results[: max(1, int(count))]:
            try:
                imported.append(self.import_result(result, category, tags, search_term=query))
            except Exception as exc:  # noqa: BLE001 - 单条素材失败不影响整批
                logger.warning("跳过图库素材 provider=%s id=%s: %s", provider, result.get("remote_id"), exc)
        return imported
