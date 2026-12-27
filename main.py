from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from core.adapter import IMCapability
from core.chat import (
    Group,
    KiraIMMessage,
    KiraMessageEvent,
    MessageChain,
    Session,
    User,
)
from core.chat.message_elements import Text
from core.chat.message_utils import KiraMessageBatchEvent
from core.plugin import BasePlugin, logger, on, register

from .cache import JsonCache
from .hardware_inspection import HardwareInspector, InspectionError
from .images import collect_images
from .models import NandQuery, WarrantyQuery, WarrantyResult
from .providers import build_nand_provider, build_providers
from .providers.nand import NandProvider
from .vision_client import VisionClient, VisionProviderError, normalize_model_refs

REGION_ALIASES = {
    "中国": "CN",
    "大陆": "CN",
    "国内": "CN",
    "cn": "CN",
    "香港": "HK",
    "hk": "HK",
    "台湾": "TW",
    "tw": "TW",
    "美国": "US",
    "us": "US",
}
REGION_DISPLAY = {
    "CN": "中国",
    "HK": "中国香港",
    "TW": "中国台湾",
    "US": "美国",
}

_INSPECTION_MARKER = "_online_hardware_inspection"
_INSPECTION_PROMPT_KEY = "_online_hardware_prompt"
_INSPECTION_TRIGGER = "[ONLINE_HARDWARE_INSPECTION_RESULT]"
_HARDWARE_TOOL_NAMES = {
    "hardware_warranty_check",
    "hardware_nand_lookup",
    "hardware_disk_inspection",
    "hardware_inspection_result",
}
_INSPECTION_JOB_TTL_SECONDS = 30 * 60
_INSPECTION_MAX_JOBS = 8
_INSPECTION_MAX_JOBS_PER_SESSION = 2


@dataclass
class _InspectionJob:
    """State for one subagent disk inspection job."""

    job_id: str
    session_id: str
    key: str
    created_at: float
    task: asyncio.Task | None = None
    status: str = "running"
    result: str = ""


def _register_tool(*, name, description, params, timeout=None):
    """Register a tool with a timeout when the running KiraAI supports it."""
    try:
        return register.tool(
            name=name,
            description=description,
            params=params,
            timeout=timeout,
        )
    except TypeError:
        return register.tool(name=name, description=description, params=params)


CAPABILITY_PROMPT = """【在线硬件查询】
本会话已挂载以下硬件工具：
- hardware_warranty_check：西数/东芝/闪迪/致态的保修状态与到期日
- hardware_nand_lookup：NAND 颗粒 Part Number / Flash ID 解码；query_type 由你按内容选择 part_number 或 flash_id
- hardware_disk_inspection：硬盘标签照片鉴伪（主会话后台报告；子代理启动后台任务并返回 job_id）
- hardware_inspection_result：取回子代理硬盘图片分析任务的结果（仅限本会话任务；主会话不要调用；可等待 0–30 秒）
规则：
1. 所有工具返回都只提供事实或状态，不直接面向用户；由调用方决定如何呈现。语气、称呼、情绪可以自由发挥，但序列号、型号、日期、保修状态等事实必须与工具结果保持一致，不要改写、换算或补全，也不要直接复读整段工具输出。
2. 用户用自然语言提到硬盘、质保、保修、颗粒、序列号，或发来硬盘照片时，先调用对应工具，不要凭记忆作答。
3. 工具没有给出的信息就不要说；宁可说“查不到”，也不要猜。
4. 品牌、序列号或查询类型不明确时，先向用户追问或让用户发送图片，不要猜；只有用户提供图片且参数留空时才交给图片识别。质保自动查询仅支持西部数据、东芝、闪迪、致态；超出范围不要调用工具，也不要假装查询过，直接说明暂不支持自动查询。
5. 主会话中的硬盘图片分析是异步的：工具受理后只需简短告知用户已开始，不要编造分析结果；报告完成后会回到你这里，再由你按人设转述给用户。子代理调用 hardware_disk_inspection 时会立即得到 job_id，不会等待结果；子代理应继续其他查询，并在最终回答前调用 hardware_inspection_result 取回报告，再把结论与依据整理后返回调用方。"""


class OnlineHardwarePlugin(BasePlugin):
    def __init__(self, ctx, cfg: dict):
        super().__init__(ctx, cfg)
        self.plugin_cfg = cfg

        self.warranty_enabled = bool(cfg.get("warranty_enabled", True))
        self.nand_enabled = bool(cfg.get("nand_enabled", True))
        self.inspection_enabled = bool(cfg.get("inspect_enabled", False))
        self.default_region = self._normalize_region(cfg.get("warranty_default_region", "CN"))
        self.cache_ttl_seconds = int(cfg.get("warranty_cache_ttl_seconds", 7 * 24 * 3600))
        self.warranty_timeout = int(cfg.get("warranty_timeout_seconds", 15))

        self.inspector = HardwareInspector(
            str(cfg.get("inspect_api_base", "") or ""),
            str(cfg.get("inspect_api_key", "") or ""),
            str(cfg.get("inspect_model", "") or ""),
            int(cfg.get("inspect_timeout_seconds", 180)),
        )
        self.providers = build_providers(self.warranty_timeout)
        self.nand_provider = build_nand_provider(
            int(cfg.get("nand_timeout_seconds", 15)),
            str(cfg.get("nand_api_base", "") or ""),
        )

        self.image_recognition_enabled = bool(cfg.get("vision_enabled", True))
        vision_models = [
            str(cfg.get("vision_model", "") or "").strip(),
            *normalize_model_refs(cfg.get("vision_fallback_models", [])),
        ]
        self.vision_client = VisionClient(
            ctx,
            vision_models,
            timeout_seconds=int(cfg.get("vision_timeout_seconds", 60)),
            logger=logger,
        )
        self.image_prompt = str(cfg.get("vision_image_prompt", "") or "").strip()
        self.nand_image_prompt = str(cfg.get("vision_nand_prompt", "") or "").strip()

        self.cache: JsonCache | None = None
        self._inspection_tasks: dict[str, asyncio.Task] = {}
        self._inspection_jobs: dict[str, _InspectionJob] = {}

    async def initialize(self):
        if self.cache is not None:
            return
        data_dir = self.ctx.get_plugin_data_dir()
        if data_dir is None:
            raise RuntimeError("KiraAI 未识别插件数据目录，请通过插件管理器加载")
        self.cache = JsonCache(Path(data_dir) / "cache.json", self.cache_ttl_seconds)
        logger.info(
            "[online_hardware] initialized warranty=%s nand=%s inspection=%s",
            self.warranty_enabled,
            self.nand_enabled,
            self.inspection_enabled,
        )

    async def terminate(self):
        tasks = list(self._inspection_tasks.values())
        self._inspection_tasks.clear()
        for job in self._inspection_jobs.values():
            if job.task is not None:
                tasks.append(job.task)
        self._inspection_jobs.clear()
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.warning("[online_hardware] inspection task failed during unload")
        self.cache = None

    # ------------------------------------------------------------------ hooks

    @on.llm_request(priority=-110)
    async def inject_capability_prompt(self, event, request, _tag_set=None, *_):
        """Tell the model which tools exist and inject async inspection results."""
        if self._has_hardware_tool(request):
            try:
                injected = False
                for prompt in request.system_prompt:
                    if getattr(prompt, "name", "") == "tools":
                        prompt.content = f"{prompt.content}\n\n{CAPABILITY_PROMPT}"
                        injected = True
                        break
                if not injected:
                    from core.prompt_manager import Prompt

                    request.system_prompt.append(
                        Prompt(CAPABILITY_PROMPT, name="online_hardware")
                    )
            except Exception as exc:
                logger.warning(
                    "[online_hardware] capability prompt injection failed: %s", exc
                )
        try:
            inspection_prompt = self._notification_prompt(event)
            if inspection_prompt:
                from core.prompt_manager import Prompt

                request.user_prompt.append(
                    Prompt(
                        inspection_prompt,
                        name="online_hardware_inspection",
                        source="online_hardware",
                        persist=False,
                    )
                )
        except Exception as exc:
            logger.warning("[online_hardware] inspection prompt injection failed: %s", exc)

    @staticmethod
    def _has_hardware_tool(request) -> bool:
        tool_set = getattr(request, "tool_set", None)
        tools = getattr(tool_set, "tools", None) or []
        return any(
            getattr(tool, "name", "") in _HARDWARE_TOOL_NAMES for tool in tools
        )

    @staticmethod
    def _notification_prompt(event) -> str:
        extras = []
        event_extra = getattr(event, "extra", None)
        if isinstance(event_extra, dict):
            extras.append(event_extra)
        for message in getattr(event, "messages", None) or []:
            extra = getattr(message, "extra", None)
            if isinstance(extra, dict):
                extras.append(extra)
        for extra in extras:
            if extra.get(_INSPECTION_MARKER):
                return str(extra.get(_INSPECTION_PROMPT_KEY) or "")
        return ""

    # ----------------------------------------------------------- misc helpers

    @staticmethod
    def _user_text(event) -> str:
        parts: list[str] = []
        for message in getattr(event, "messages", None) or []:
            text = getattr(message, "message_str", "") or ""
            if text:
                parts.append(text)
                continue
            chain = getattr(message, "chain", None) or []
            parts.append("".join(el.text for el in chain if isinstance(el, Text)))
        return "\n".join(parts)

    @staticmethod
    def _normalize_region(value) -> str:
        normalized = str(value or "").strip()
        return REGION_ALIASES.get(normalized.lower(), normalized.upper() or "CN")

    def _resolve_brand(self, value) -> str | None:
        normalized = str(value or "").strip().lower()
        if normalized not in self.providers:
            return None
        return normalized

    @staticmethod
    def _clean_serial(value) -> str:
        return str(value or "").strip().strip("-_").upper()

    @staticmethod
    def _serial_key(value: str) -> str:
        return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())

    def _serial_from_user(self, event, serial: str) -> bool:
        needle = self._serial_key(serial)
        return bool(needle) and needle in self._serial_key(self._user_text(event))

    @staticmethod
    def _parse_json_object(raw: str) -> dict:
        text = str(raw or "").strip()
        start, end = text.find("{"), text.rfind("}")
        if 0 <= start < end:
            try:
                value = json.loads(text[start:end + 1])
            except (ValueError, TypeError):
                value = None
            if isinstance(value, dict):
                return value
        parsed: dict[str, str] = {}
        for key in ("brand", "serial", "pn", "type"):
            match = re.search(rf'"{key}"\s*:\s*"([^"\n]*)"', text, re.I)
            if match:
                parsed[key] = match.group(1).strip()
        return parsed

    def _format_result(self, result: WarrantyResult, from_cache: bool = False) -> str:
        prefix = "质保查询"
        if from_cache:
            prefix += "(缓存)"
        lines = [
            f"{prefix}：{result.brand}",
            f"序列号：{result.serial}",
            f"质保状态：{result.status}",
            f"型号：{result.model}",
            f"描述：{result.message or '未知'}",
        ]
        if result.expire_date and result.expire_date != "未知":
            lines.append(f"到期日期：{result.expire_date}")
        if result.region and result.region != "未知":
            lines.append(f"地区：{REGION_DISPLAY.get(result.region, result.region)}")
        if result.source_url:
            lines.append(result.source_url)
        return "\n".join(lines)

    @staticmethod
    def _vision_failure(reason: str) -> str:
        """Return a neutral tool result so the model can compose the reply."""
        return f"图片识别失败：{reason}。"

    async def _warranty_from_image(
        self, image, brand_hint: str, region: str = ""
    ) -> WarrantyQuery | None:
        prompt = self.image_prompt or (
            "从图片里的产品标签提取品牌和序列号SN。"
            "只返回JSON，不要解释，格式："
            "{\"brand\":\"western_digital或toshiba或sandisk或ymtc或unknown\","
            "\"serial\":\"SN\"}。如果识别不到serial就返回空字符串。"
        )
        if brand_hint:
            prompt += f"\n用户提到的品牌：{brand_hint}"
        raw = await self.vision_client.complete(prompt, image)
        payload = self._parse_json_object(raw)
        brand = str(payload.get("brand", "")).lower()
        serial = self._clean_serial(payload.get("serial", ""))
        brand_id = self._resolve_brand(brand)
        if not brand_id or len(serial) < 4:
            return None
        provider = self.providers[brand_id]
        return WarrantyQuery(
            brand=brand_id,
            brand_name=provider.display_name,
            serial=serial,
            region=self._normalize_region(region) if region else self.default_region,
        )

    async def _nand_from_image(self, image) -> NandQuery | None:
        prompt = self.nand_image_prompt or (
            "从图片中的 NAND Flash 芯片丝印提取完整 Part Number 或 Flash ID。"
            "优先识别厂商型号，如 MT29F、K9、H27、TC58 等；不要把日期码、批次码、封装码或控制器型号当作 PN。"
            "只返回JSON，不要解释。格式：{\"pn\":\"完整型号字符串\",\"type\":\"part_number或flash_id\"}。"
            "无法确认时返回 {\"pn\":\"\",\"type\":\"\"}。"
        )
        raw = await self.vision_client.complete(prompt, image)
        payload = self._parse_json_object(raw)
        query = str(payload.get("pn", "")).strip()
        if not query:
            return None
        query_type = str(payload.get("type", "")).strip().lower()
        if query_type == "pn":
            query_type = "part_number"
        if query_type not in {"part_number", "flash_id"}:
            raise ValueError(
                "状态：未能从图片判断查询类型。请向用户确认是 Part Number 还是 Flash ID。"
            )
        return self._normalize_nand_query(query, query_type)

    def _normalize_nand_query(self, value, query_type: str = "") -> NandQuery:
        cleaned = "".join(str(value or "").split()).replace(",", "").upper()
        if not cleaned:
            raise ValueError(
                "状态：查询内容为空。请向用户补问 Part Number 或 Flash ID，"
                "或让用户发送芯片丝印图片。"
            )
        if query_type not in {"part_number", "flash_id"}:
            raise ValueError(
                "状态：缺少查询类型。请向用户确认是 Part Number 还是 Flash ID，"
                "不要猜测。"
            )
        return NandQuery(query=cleaned, query_type=query_type)

    # --------------------------------------------------------- inspection jobs

    @staticmethod
    def _event_session(event) -> tuple[object | None, str]:
        target = getattr(event, "target_session", None) or getattr(
            event, "session", None
        )
        session_id = str(
            getattr(target, "sid", "") or getattr(event, "sid", "") or ""
        ).strip()
        return target, session_id

    def _prune_inspection_jobs(self) -> None:
        now = time.time()
        for job_id, job in list(self._inspection_jobs.items()):
            if job.task is not None and not job.task.done():
                continue
            if now - job.created_at >= _INSPECTION_JOB_TTL_SECONDS:
                self._inspection_jobs.pop(job_id, None)

    def _find_running_inspection_job(
        self, session_id: str, key: str
    ) -> _InspectionJob | None:
        for job in self._inspection_jobs.values():
            if (
                job.session_id == session_id
                and job.key == key
                and job.status == "running"
                and job.task is not None
                and not job.task.done()
            ):
                return job
        return None

    def _ensure_inspection_job_capacity(self, session_id: str) -> bool:
        self._prune_inspection_jobs()
        while True:
            jobs = list(self._inspection_jobs.values())
            session_jobs = [job for job in jobs if job.session_id == session_id]
            global_full = len(jobs) >= _INSPECTION_MAX_JOBS
            session_full = len(session_jobs) >= _INSPECTION_MAX_JOBS_PER_SESSION
            if not global_full and not session_full:
                return True
            candidates: list[_InspectionJob] = []
            if session_full:
                candidates = [
                    job
                    for job in session_jobs
                    if job.task is not None and job.task.done()
                ]
            if not candidates and global_full:
                candidates = [
                    job
                    for job in jobs
                    if job.task is not None and job.task.done()
                ]
            if not candidates:
                return False
            victim = min(candidates, key=lambda job: job.created_at)
            self._inspection_jobs.pop(victim.job_id, None)

    def _start_inspection_job(
        self,
        session_id: str,
        key: str,
        sources: list[str],
        note: str,
    ) -> _InspectionJob | None:
        if not self._ensure_inspection_job_capacity(session_id):
            return None
        job_id = f"inspect_{uuid.uuid4().hex}"
        job = _InspectionJob(
            job_id=job_id,
            session_id=session_id,
            key=key,
            created_at=time.time(),
        )
        self._inspection_jobs[job_id] = job
        job.task = asyncio.create_task(
            self._run_inspection_job(job_id, sources, note)
        )
        return job

    async def _run_inspection_job(
        self,
        job_id: str,
        sources: list[str],
        note: str,
    ) -> None:
        job = self._inspection_jobs.get(job_id)
        if job is None:
            return
        try:
            prompt, _ = await self._build_inspection_prompt(
                sources, note, is_subagent=True
            )
        except asyncio.CancelledError:
            job.status = "cancelled"
            raise
        except Exception as exc:  # noqa: BLE001 - keep the job alive for the caller
            logger.warning("[online_hardware] disk inspection job failed: %s", exc)
            job.status = "failed"
            job.result = (
                "【硬盘图片鉴伪未完成】分析出现异常。"
                "请如实返回给调用方并建议稍后重试，不要编造任何分析结论。"
            )
        else:
            job.status = "done"
            job.result = prompt

    @staticmethod
    def _started_inspection_message(job_id: str) -> str:
        return (
            f"状态：已开始后台分析硬盘照片（job_id={job_id}）。"
            "请继续其他查询，不要编造任何分析结论；最终回答前调用 "
            "hardware_inspection_result 取回报告，再整理后返回调用方。"
        )

    @staticmethod
    def _running_inspection_message(job_id: str) -> str:
        return (
            f"状态：这张硬盘照片已在后台分析中（job_id={job_id}）。"
            "请继续其他查询，最终回答前调用 hardware_inspection_result 取回报告。"
        )

    # ------------------------------------------------------------------ tools

    @_register_tool(
        name="hardware_warranty_check",
        description=(
            "当用户要求查询西数、东芝、闪迪、致态的保修或质保状态时调用。"
            "brand 只接受下面列出的品牌 ID；品牌无法确定时不要猜，先向用户追问，"
            "或让用户发送产品标签图片后省略该参数。用户提供图片且未说明序列号时，"
            "serial 留空，由图片识别提取；用户没有提供序列号时先追问，不要编造。"
            "工具只返回官网查到的完整字段和状态，不直接面向用户；由调用方决定如何呈现。"
        ),
        params={
            "type": "object",
            "properties": {
                "brand": {
                    "type": "string",
                    "enum": ["western_digital", "toshiba", "sandisk", "ymtc"],
                    "description": (
                        "品牌 ID：western_digital（西数）、toshiba（东芝）、"
                        "sandisk（闪迪）、ymtc（致态）；不确定时不要传，先向用户追问"
                    ),
                },
                "serial": {
                    "type": "string",
                    "description": (
                        "序列号，必须逐字复制用户消息里的原文；用户没有提供时不要传，"
                        "先追问，或让用户发送产品标签图片"
                    ),
                },
                "region": {"type": "string", "description": "地区代码或中文地区名，留空使用默认地区"},
            },
            "required": [],
        },
        timeout=90,
    )
    async def hardware_warranty_check(
        self,
        event: KiraMessageBatchEvent,
        brand: str = "",
        serial: str = "",
        region: str = "",
    ) -> str:
        if not self.warranty_enabled:
            return "状态：质保查询功能已关闭。"
        if self.cache is None:
            return "状态：插件尚未完成初始化，暂时无法查询质保。"

        brand_hint = brand
        brand_id = self._resolve_brand(brand)
        serial_value = self._clean_serial(serial)
        trusted = self._serial_from_user(event, serial_value) if serial_value else False

        try:
            query = None
            if self.image_recognition_enabled and not (brand_id and trusted):
                images = await collect_images(event, self.ctx, limit=1)
                if images:
                    query = await self._warranty_from_image(images[0], brand_hint, region)
                    if query is None and not trusted:
                        return self._vision_failure("未能从图片中识别出品牌和序列号")

            if query is None:
                if not brand_id:
                    supported = "、".join(provider.display_name for provider in self.providers.values())
                    return (
                        f"状态：缺少品牌，未开始查询。支持品牌：{supported}。"
                        "请向用户确认品牌，或让用户发送产品标签图片。"
                    )
                if not serial_value:
                    return (
                        "状态：缺少序列号，未开始查询。请向用户补问完整序列号，"
                        "或让用户发送产品标签图片。"
                    )
                if not trusted:
                    logger.warning("[online_hardware] rejected serial absent from user input")
                    return (
                        "状态：序列号与用户消息不一致，已拒绝查询。请从用户原话中逐字复制序列号；"
                        "如果用户没有给出完整序列号，请补问，或让用户发送产品标签图片。"
                    )
                provider = self.providers[brand_id]
                query = WarrantyQuery(
                    brand=brand_id,
                    brand_name=provider.display_name,
                    serial=serial_value,
                    region=self._normalize_region(region) if region else self.default_region,
                )

            key = f"{query.brand}:{query.region}:{query.serial}".lower()
            cached = self.cache.get(key)
            if cached is not None:
                return self._format_result(cached, from_cache=True)

            provider = self.providers[query.brand]
            result = await provider.query(query)
            self.cache.set(key, result)
            return self._format_result(result)
        except VisionProviderError:
            return self._vision_failure("视觉模型调用失败，请检查视觉模型配置")
        except Exception as exc:
            logger.warning("[online_hardware] warranty query failed: %s", exc)
            return f"状态：质保查询失败：{exc}"

    @_register_tool(
        name="hardware_nand_lookup",
        description=(
            "当用户要求查询 NAND 颗粒、Flash ID、物料型号或颗粒解码时调用。"
            "query_type 由你根据用户给出的内容判断：厂商型号填 part_number，"
            "十六进制 Flash ID 填 flash_id；不确定时先向用户确认，不要猜。"
            "用户只提供芯片图片时 query 留空，由图片识别决定类型。"
            "工具只返回完整字段和状态，不直接面向用户；由调用方决定如何呈现。"
        ),
        params={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Part Number 或 Flash ID；只有图片时留空"},
                "query_type": {
                    "type": "string",
                    "enum": ["part_number", "flash_id"],
                    "description": (
                        "提供 query 时必填：厂商型号（如 MT29F64G08CBABA）填 part_number，"
                        "十六进制 Flash ID（如 89A4643CA57C00）填 flash_id；"
                        "只发图片、query 留空时可以省略"
                    ),
                },
            },
            "required": [],
        },
        timeout=90,
    )
    async def hardware_nand_lookup(
        self,
        event: KiraMessageBatchEvent,
        query: str = "",
        query_type: str = "",
    ) -> str:
        if not self.nand_enabled:
            return "状态：NAND 物料查询功能已关闭。"

        try:
            nand_query = None
            raw_query = str(query or "").strip()
            if raw_query:
                nand_query = self._normalize_nand_query(raw_query, query_type)
            elif self.image_recognition_enabled:
                images = await collect_images(event, self.ctx, limit=1)
                if not images:
                    return (
                        "状态：缺少 NAND Part Number 或 Flash ID，未开始查询。"
                        "请向用户补问完整型号或 Flash ID，或让用户发送芯片丝印图片。"
                    )
                nand_query = await self._nand_from_image(images[0])
                if nand_query is None:
                    return self._vision_failure("未能从图片中识别出 NAND 型号或 Flash ID")
            else:
                return (
                    "状态：缺少 NAND Part Number 或 Flash ID，未开始查询。"
                    "请向用户补问完整型号或 Flash ID。"
                )

            result = await self.nand_provider.query(nand_query)
            return NandProvider.format_result(result)
        except VisionProviderError:
            return self._vision_failure("视觉模型调用失败，请检查视觉模型配置")
        except ValueError as exc:
            return str(exc)
        except Exception as exc:
            logger.warning("[online_hardware] nand query failed: %s", exc)
            return f"状态：NAND 物料查询失败：{exc}"

    @_register_tool(
        name="hardware_disk_inspection",
        description=(
            "当用户发送或引用同一块机械硬盘的 1-3 张照片并要求鉴定硬盘真假、"
            "检查标签矛盾或分析硬盘图片时调用。note 可传入用户补充说明。"
            "主会话中分析在后台进行，工具会立即返回受理结果；此时只需简短告知用户正在分析，"
            "不要编造结论。子代理调用时会立即返回 job_id，不等待分析完成；"
            "请继续其他查询，并在最终回答前调用 hardware_inspection_result 取回报告。"
            "工具结果只提供事实和状态，不直接面向用户；由调用方决定如何呈现。"
            "主会话完成后报告会回到调用方；子代理取回报告后整理返回父代理。"
        ),
        params={
            "type": "object",
            "properties": {
                "note": {"type": "string", "description": "用户补充说明，可为空"},
            },
            "required": [],
        },
        timeout=90,
    )
    async def hardware_disk_inspection(
        self,
        event: KiraMessageBatchEvent,
        note: str = "",
    ) -> str:
        if not self.inspection_enabled:
            return "状态：硬盘图片分析功能已关闭。"
        try:
            images = await collect_images(event, self.ctx, limit=3)
            if not 1 <= len(images) <= 3:
                return (
                    "状态：缺少硬盘照片，未开始分析。请让用户发送或引用同一块机械硬盘的"
                    " 1-3 张照片。"
                )
            sources = [await image.to_data_url() for image in images]
        except InspectionError as exc:
            return f"状态：硬盘图片分析未开始：{exc}"
        except Exception as exc:
            logger.warning("[online_hardware] disk image collection failed: %s", exc)
            return "状态：硬盘图片分析失败，未开始分析，请稍后重试。"

        target, session_id = self._event_session(event)
        if not session_id:
            return "状态：无法确定当前会话，未开始硬盘图片分析。"
        is_subagent = getattr(target, "kind", "") == "subagent"
        note_text = str(note or "").strip()
        key = str(getattr(event, "event_id", "") or f"{session_id}:{id(event)}")

        if is_subagent:
            existing = self._find_running_inspection_job(session_id, key)
            if existing is not None:
                return self._running_inspection_message(existing.job_id)
            job = self._start_inspection_job(session_id, key, sources, note_text)
            if job is None:
                return (
                    "状态：当前后台分析任务过多，请稍后再试。"
                    "已启动的任务可用 hardware_inspection_result 取回。"
                )
            return self._started_inspection_message(job.job_id)

        running = self._inspection_tasks.get(key)
        if running is not None and not running.done():
            return "状态：这张硬盘照片已在后台分析中，报告完成后会回到你这里。"

        task = asyncio.create_task(self._run_inspection(session_id, sources, note_text))
        self._inspection_tasks[key] = task
        task.add_done_callback(
            lambda done, key=key: self._discard_inspection_task(key, done)
        )
        return (
            "状态：已开始后台分析硬盘照片。请简短告诉用户正在分析，"
            "现在不要编造任何分析结论；报告完成后会回到你这里，再由你按人设回复用户。"
        )

    @_register_tool(
        name="hardware_inspection_result",
        description=(
            "查询子代理硬盘图片分析任务的结果（主会话不要调用）。"
            "子代理启动 hardware_disk_inspection 后，"
            "应继续其他查询，并在最终回答前调用本工具取回报告；"
            "job_id 必须使用启动时返回的值。wait_seconds 可等待 0-30 秒，0 表示立即返回。"
            "工具只返回报告或状态，不直接面向用户；由调用方决定如何呈现。"
        ),
        params={
            "type": "object",
            "properties": {
                "job_id": {
                    "type": "string",
                    "description": "hardware_disk_inspection 返回的 job_id",
                },
                "wait_seconds": {
                    "type": "integer",
                    "description": "最多等待秒数，0 表示立即返回，最大 30",
                    "minimum": 0,
                    "maximum": 30,
                    "default": 0,
                },
            },
            "required": ["job_id"],
        },
        timeout=45,
    )
    async def hardware_inspection_result(
        self,
        event: KiraMessageBatchEvent,
        job_id: str = "",
        wait_seconds: int = 0,
    ) -> str:
        if not self.inspection_enabled:
            return "状态：硬盘图片分析功能已关闭。"
        job_id = str(job_id or "").strip().strip("\"'")
        if not job_id:
            return "状态：缺少 job_id。请使用 hardware_disk_inspection 返回的 job_id。"
        self._prune_inspection_jobs()
        job = self._inspection_jobs.get(job_id)
        if job is None:
            return "状态：未找到该硬盘图片分析任务，可能已完成并过期，请重新发起。"
        _, session_id = self._event_session(event)
        if not session_id or job.session_id != session_id:
            return "状态：该硬盘图片分析任务不属于当前会话，无法取回。"
        try:
            wait = int(wait_seconds or 0)
        except (TypeError, ValueError):
            wait = 0
        wait = max(0, min(wait, 30))
        if job.status == "running" and job.task is not None and wait > 0:
            await asyncio.wait({job.task}, timeout=wait)
        if job.status == "running":
            if job.task is not None and job.task.done():
                if job.task.cancelled():
                    job.status = "cancelled"
                else:
                    job.status = "failed"
                    job.result = (
                        "【硬盘图片鉴伪未完成】分析出现异常。"
                        "请如实返回给调用方并建议稍后重试，不要编造任何分析结论。"
                    )
            else:
                return (
                    f"状态：硬盘图片分析仍在进行中（job_id={job_id}）。"
                    "请继续其他查询，稍后再调用 hardware_inspection_result 取回结果。"
                )
        if job.status == "cancelled":
            return "状态：该硬盘图片分析任务已取消，请重新发起。"
        if job.status == "failed":
            return job.result or "状态：硬盘图片分析失败，请稍后重试。"
        return job.result or "状态：硬盘图片分析没有返回结果，请稍后重试。"

    def _discard_inspection_task(self, key: str, task: asyncio.Task) -> None:
        if self._inspection_tasks.get(key) is task:
            self._inspection_tasks.pop(key, None)

    async def _run_inspection(
        self,
        session_id: str,
        sources: list[str],
        note: str,
    ) -> None:
        prompt, body = await self._build_inspection_prompt(
            sources, note, is_subagent=False
        )
        if await self._publish_inspection_result(session_id, prompt):
            return
        await self._send_inspection_fallback(session_id, body)

    async def _build_inspection_prompt(
        self,
        sources: list[str],
        note: str,
        *,
        is_subagent: bool,
    ) -> tuple[str, str]:
        try:
            report = await self.inspector.analyze(sources, note)
            body = report.render()
            if is_subagent:
                prompt = (
                    "【硬盘图片鉴伪完成】以下是硬盘照片分析报告。"
                    "请把结论与依据整理后返回给调用方，"
                    "型号、日期、数字等事实逐字引用，不要编造报告之外的内容。\n\n"
                    f"{body}"
                )
            else:
                prompt = (
                    "【硬盘图片鉴伪完成】以下是后台生成的硬盘照片分析报告。"
                    "请按你当前的人设向用户回复，结论与依据以报告为准，"
                    "型号、日期、数字等事实逐字引用，不要编造报告之外的内容。\n\n"
                    f"{body}"
                )
        except InspectionError as exc:
            body = f"【硬盘图片鉴伪未完成】分析没有得出结果，原因：{exc}"
            if is_subagent:
                prompt = (
                    "【硬盘图片鉴伪未完成】分析没有得出结果，原因如下。"
                    "请如实返回给调用方，不要编造任何分析结论。\n\n"
                    f"{exc}"
                )
            else:
                prompt = (
                    "【硬盘图片鉴伪未完成】后台分析没有得出结果，原因如下。"
                    "请如实告知用户，不要编造任何分析结论。\n\n"
                    f"{exc}"
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[online_hardware] disk inspection failed: %s", exc)
            body = "【硬盘图片鉴伪未完成】分析出现异常，请稍后重试。"
            if is_subagent:
                prompt = (
                    "【硬盘图片鉴伪未完成】分析出现异常。"
                    "请如实返回给调用方并建议稍后重试，不要编造任何分析结论。"
                )
            else:
                prompt = (
                    "【硬盘图片鉴伪未完成】后台分析出现异常。"
                    "请如实告知用户稍后重试，不要编造任何分析结论。"
                )
        return prompt, body

    async def _publish_inspection_result(self, sid: str, prompt: str) -> bool:
        try:
            event = await self._build_inspection_event(sid, prompt)
            await self.ctx.event_bus.publish(event)
            return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[online_hardware] failed to publish inspection result: %s", exc)
            return False

    async def _build_inspection_event(self, sid: str, prompt: str):
        parts = str(sid or "").split(":", 2)
        if len(parts) != 3 or not parts[0] or not parts[2]:
            raise ValueError(f"invalid session id: {sid!r}")
        adapter_name, session_type, target_session_id = parts
        session_type = session_type or "dm"
        session = None
        session_mgr = getattr(self.ctx, "session_mgr", None)
        resolve = getattr(session_mgr, "resolve_session", None)
        if callable(resolve):
            try:
                session = await resolve(sid, include_content=False)
            except Exception as exc:
                logger.warning("[online_hardware] resolve session failed: %s", exc)
        if session is not None:
            adapter_name = str(getattr(session, "adapter_name", "") or adapter_name)
            session_type = str(getattr(session, "session_type", "") or session_type)
            target_session_id = str(
                getattr(session, "peer_id", "")
                or getattr(session, "session_id", "")
                or target_session_id
            )
        adapter = self.ctx.adapter_mgr.get_adapter(adapter_name)
        if adapter is None:
            raise RuntimeError(f"adapter not found: {adapter_name}")
        supported = await self._supported_message_elements(adapter)
        now = int(time.time())
        adapter_config = getattr(adapter, "config", None)
        self_id = ""
        if isinstance(adapter_config, dict):
            self_id = str(adapter_config.get("self_id", "") or "")
        message = KiraIMMessage(
            timestamp=now,
            sender=User(user_id="system_proactive", nickname="系统"),
            group=Group(group_id=target_session_id) if session_type == "gm" else None,
            message_id=f"online_hardware_{uuid.uuid4().hex}",
            self_id=self_id,
            chain=MessageChain([Text(_INSPECTION_TRIGGER)]),
            is_notice=False,
            is_mentioned=True,
        )
        message.extra = {
            _INSPECTION_MARKER: message.message_id,
            _INSPECTION_PROMPT_KEY: prompt,
        }
        event = KiraMessageEvent(
            adapter=adapter.info,
            message=message,
            timestamp=now,
            supported_elements=supported,
        )
        event.session = Session(
            adapter_name=adapter_name,
            session_type=session_type,
            peer_id=target_session_id,
            kind="im",
        )
        trigger = getattr(event, "trigger", None)
        if callable(trigger):
            trigger(force=True)
        return event

    @staticmethod
    async def _supported_message_elements(adapter) -> list[str]:
        try:
            capability = adapter.get_capability(IMCapability)
            if capability is None:
                return []
            metadata = capability.get_message_metadata()
            if hasattr(metadata, "__await__"):
                metadata = await metadata
        except Exception:
            return []
        return [str(item) for item in (getattr(metadata, "supported_elements", None) or [])]

    async def _send_inspection_fallback(self, sid: str, body: str) -> None:
        try:
            await self.ctx.send_message_chain(sid, MessageChain([Text(body)]))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[online_hardware] failed to send inspection fallback: %s", exc)
