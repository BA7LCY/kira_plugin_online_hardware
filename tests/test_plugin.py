from __future__ import annotations

import asyncio
import json
import re
import shutil
import sys
import types
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace


def _install_core_stubs() -> None:
    """Provide minimal KiraAI interfaces so tests do not need framework deps."""
    core = types.ModuleType("core")
    core.__path__ = []

    plugin_module = types.ModuleType("core.plugin")

    class BasePlugin:
        def __init__(self, ctx, cfg):
            self.ctx = ctx
            self.plugin_cfg = cfg

    class Register:
        def __init__(self):
            self.tools = {}

        def tool(self, *, name, description, params, timeout=None):
            def decorator(func):
                self.tools[name] = params
                return func
            return decorator

    class Logger:
        @staticmethod
        def info(*args, **kwargs):
            return None

        @staticmethod
        def warning(*args, **kwargs):
            return None

    plugin_module.BasePlugin = BasePlugin
    plugin_module.register = Register()
    plugin_module.logger = Logger()
    plugin_module.Priority = type("Priority", (), {"HIGH": 50})
    hook_priorities = []

    class On:
        @staticmethod
        def after_xml_parse(*args, **kwargs):
            return lambda func: func

        @staticmethod
        def llm_request(*args, **kwargs):
            hook_priorities.append(kwargs.get("priority", 0))
            return lambda func: func

    plugin_module.on = On()
    plugin_module.hook_priorities = hook_priorities

    chat_module = types.ModuleType("core.chat")
    chat_module.__path__ = []

    class MessageChain:
        def __init__(self, message_list=None):
            self.message_list = message_list or []

        def append(self, item):
            self.message_list.append(item)

        def clear(self):
            self.message_list.clear()

        def __iter__(self):
            return iter(self.message_list)

        def __len__(self):
            return len(self.message_list)

        def __getitem__(self, index):
            return self.message_list[index]

    class User:
        def __init__(self, user_id="", nickname=""):
            self.user_id = user_id
            self.nickname = nickname

    class Group:
        def __init__(self, group_id=""):
            self.group_id = group_id

    class Session:
        def __init__(
            self,
            adapter_name="",
            session_type="dm",
            session_id="",
            peer_id=None,
            kind="im",
            parent_id=None,
            **kwargs,
        ):
            self.adapter_name = adapter_name
            self.session_type = session_type
            self.session_id = peer_id or session_id
            self.peer_id = self.session_id
            self.kind = kind
            self.parent_id = parent_id
            self.__dict__.update(kwargs)

        @property
        def sid(self):
            return f"{self.adapter_name}:{self.session_type}:{self.peer_id}"

    class KiraIMMessage:
        def __init__(self, **kwargs):
            self.extra = kwargs.pop("extra", None)
            self.__dict__.update(kwargs)

    class KiraMessageEvent:
        def __init__(self, **kwargs):
            self._process_strategy = kwargs.pop("_process_strategy", "discard")
            self.__dict__.update(kwargs)

        def trigger(self, force=False):
            self._process_strategy = "trigger"

    chat_module.MessageChain = MessageChain
    chat_module.User = User
    chat_module.Group = Group
    chat_module.Session = Session
    chat_module.KiraIMMessage = KiraIMMessage
    chat_module.KiraMessageEvent = KiraMessageEvent

    adapter_module = types.ModuleType("core.adapter")

    class IMCapability:
        pass

    adapter_module.IMCapability = IMCapability

    prompt_module = types.ModuleType("core.prompt_manager")

    class Prompt:
        def __init__(self, content, name="", source="", persist=True):
            self.content = content
            self.name = name
            self.source = source
            self.persist = persist

    prompt_module.Prompt = Prompt
    message_utils = types.ModuleType("core.chat.message_utils")

    class KiraMessageBatchEvent:
        pass

    message_utils.KiraMessageBatchEvent = KiraMessageBatchEvent

    elements = types.ModuleType("core.chat.message_elements")

    class Text:
        def __init__(self, text):
            self.text = text

    elements.Text = Text

    class Image:
        pass

    class Reply:
        pass

    class Forward:
        pass

    elements.Image = Image
    elements.Reply = Reply
    elements.Forward = Forward

    provider_module = types.ModuleType("core.provider")

    class LLMRequest:
        def __init__(self, messages=None):
            self.messages = messages or []

    provider_module.LLMRequest = LLMRequest

    sys.modules["core"] = core
    sys.modules["core.plugin"] = plugin_module
    sys.modules["core.adapter"] = adapter_module
    sys.modules["core.prompt_manager"] = prompt_module
    sys.modules["core.chat"] = chat_module
    sys.modules["core.chat.message_utils"] = message_utils
    sys.modules["core.chat.message_elements"] = elements
    sys.modules["core.provider"] = provider_module


_install_core_stubs()

from kira_plugin_online_hardware import main as plugin_main
from kira_plugin_online_hardware.hardware_inspection import InspectionReport
from kira_plugin_online_hardware.main import OnlineHardwarePlugin
from kira_plugin_online_hardware.models import NandResult, WarrantyResult

MessageChain = sys.modules["core.chat"].MessageChain
Text = sys.modules["core.chat.message_elements"].Text


class FakeCapability:
    async def get_message_metadata(self):
        return SimpleNamespace(supported_elements=["text", "image"])


class FakeAdapter:
    def __init__(self):
        self.info = SimpleNamespace(name="webchat")
        self.config = {"self_id": "admin"}

    def get_capability(self, capability_type):
        if capability_type is sys.modules["core.adapter"].IMCapability:
            return FakeCapability()
        raise ValueError("unsupported capability")


class FakeSessionManager:
    async def resolve_session(self, sid, include_content=False):
        adapter_name, session_type, session_id = sid.split(":", 2)
        return SimpleNamespace(
            adapter_name=adapter_name,
            session_type=session_type,
            session_id=session_id,
        )


class FakeCtx:
    def __init__(self, tmp_path: Path):
        self.tmp_path = tmp_path
        self.sent_messages = []
        self.notices = []
        self.events = []
        self.publish_supported = True
        self.adapter_mgr = SimpleNamespace(get_adapter=lambda name: FakeAdapter())
        self.session_mgr = FakeSessionManager()
        self.event_bus = SimpleNamespace(publish=self._publish)

    async def _publish(self, event):
        if not self.publish_supported:
            raise RuntimeError("event bus unavailable")
        self.events.append(event)

    async def send_message_chain(self, sid, chain):
        self.sent_messages.append((sid, chain))

    async def publish_notice(self, sid, chain, **kwargs):
        self.notices.append((sid, chain, kwargs))

    def get_plugin_data_dir(self):
        return self.tmp_path


class FakeMessage:
    def __init__(self, text: str):
        self.message_str = text
        self.chain = []


class FakeEvent:
    sid = "webchat:dm:admin"
    self_id = "admin"

    def __init__(self, text: str = "", extra=None, event_id: str = "event-1"):
        self.messages = [FakeMessage(text)] if text else []
        self.extra = extra if extra is not None else {}
        self.event_id = event_id


class FakeSubAgentEvent(FakeEvent):
    """SubAgentEvent keeps the parent sid while target_session is the child."""

    def __init__(
        self,
        text: str = "",
        child_sid: str = "subagent:dm:sess_child",
        event_id: str = "subagent-event-1",
    ):
        super().__init__(text=text, event_id=event_id)
        self.adapter = SimpleNamespace(name="webchat")
        self.session = SimpleNamespace(
            sid=self.sid,
            adapter_name="webchat",
            kind="im",
        )
        self.source_session = self.session
        self.target_session = SimpleNamespace(
            sid=child_sid,
            adapter_name="subagent",
            kind="subagent",
        )


class FakeWarrantyProvider:
    display_name = "西部数据"

    def __init__(self):
        self.calls = 0

    async def query(self, query):
        self.calls += 1
        return WarrantyResult(
            ok=True,
            brand="西部数据",
            serial=query.serial,
            model="WD Blue",
            status="在保",
            expire_date="2030-01-01",
            region=query.region,
            message="测试结果",
            source_url="https://example.com",
        )


class FakeNandProvider:
    def __init__(self):
        self.calls = []

    async def query(self, query):
        self.calls.append(query)
        return NandResult(
            ok=True,
            query=query.query,
            query_type=query.query_type,
            subtitle="测试颗粒",
            vendor="Micron",
            part_number=query.query,
            chip_kind="MLC",
        )


class FakeInspector:
    async def analyze(self, images, note="", *, disk_type="auto"):
        return InspectionReport(
            text="结论：未发现明显矛盾\n疑点与依据：无",
            verdict="未发现明显矛盾",
        )


class BlockingInspector:
    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = []

    async def analyze(self, images, note="", *, disk_type="auto"):
        self.calls.append((images, note))
        self.started.set()
        await self.release.wait()
        return InspectionReport(
            text="结论：未发现明显矛盾\n疑点与依据：无",
            verdict="未发现明显矛盾",
        )


class FakeImage:
    async def to_data_url(self):
        return "[image omitted]"


def job_id_from_result(result: str) -> str:
    match = re.search(r"job_id=(inspect_[0-9a-f]+)", result)
    if match is None:
        raise AssertionError(f"job id missing from tool result: {result!r}")
    return match.group(1)


def make_plugin(tmp_path: Path, **overrides) -> OnlineHardwarePlugin:
    cfg = {
        "warranty_enabled": True,
        "nand_enabled": True,
        "inspect_enabled": True,
        "warranty_default_region": "CN",
        "warranty_cache_ttl_seconds": 60,
        "warranty_timeout_seconds": 1,
        "vision_timeout_seconds": 1,
    }
    cfg.update(overrides)
    return OnlineHardwarePlugin(FakeCtx(tmp_path), cfg)


class OnlineHardwarePluginTests(unittest.IsolatedAsyncioTestCase):
    def temporary_directory(self):
        # Keep the temporary directory outside the package: on Windows some
        # sandboxes deny creating new entries inside the plugin folder.
        root = Path(__file__).resolve().parents[2]
        path = root / f"tmp-{uuid.uuid4().hex}"
        path.mkdir(parents=True, exist_ok=True)

        class TemporaryDirectory:
            def __enter__(self):
                return str(path)

            def __exit__(self, exc_type, exc, tb):
                shutil.rmtree(path, ignore_errors=True)

        return TemporaryDirectory()

    async def test_warranty_tool_uses_provider(self):
        with self.temporary_directory() as directory:
            plugin = make_plugin(Path(directory))
            await plugin.initialize()
            plugin.providers = {"western_digital": FakeWarrantyProvider()}
            event = FakeEvent("帮我查 WXA1A12345678 的质保")

            result = await plugin.hardware_warranty_check(
                event, brand="western_digital", serial="WXA1A12345678"
            )

            self.assertIn("质保查询", result)
            self.assertIn("WD Blue", result)

    async def test_warranty_tool_rejects_serial_absent_from_user_text(self):
        with self.temporary_directory() as directory:
            plugin = make_plugin(Path(directory), vision_enabled=False)
            await plugin.initialize()
            provider = FakeWarrantyProvider()
            plugin.providers = {"western_digital": provider}

            result = await plugin.hardware_warranty_check(
                FakeEvent("帮我查一下质保"), brand="western_digital", serial="WXA1A99999999"
            )

            self.assertIn("序列号与用户消息不一致", result)
            self.assertEqual(provider.calls, 0)

    async def test_nand_tool_uses_provider(self):
        with self.temporary_directory() as directory:
            plugin = make_plugin(Path(directory))
            await plugin.initialize()
            provider = FakeNandProvider()
            plugin.nand_provider = provider

            result = await plugin.hardware_nand_lookup(
                FakeEvent(), query="MT29F64G08CBABA", query_type="part_number"
            )

            self.assertIn("NAND 物料查询", result)
            self.assertIn("Micron", result)
            self.assertEqual(provider.calls[0].query_type, "part_number")

    async def test_nand_tool_requires_model_chosen_query_type(self):
        with self.temporary_directory() as directory:
            plugin = make_plugin(Path(directory))
            await plugin.initialize()
            provider = FakeNandProvider()
            plugin.nand_provider = provider

            result = await plugin.hardware_nand_lookup(
                FakeEvent(), query="89A4643CA57C00"
            )

            self.assertIn("缺少查询类型", result)
            self.assertEqual(provider.calls, [])

    def test_single_disk_tool_registration(self):
        tools = sys.modules["core.plugin"].register.tools
        self.assertEqual(
            set(tools),
            {"hardware_warranty_check", "hardware_nand_lookup", "hardware_disk_inspection"},
        )
        self.assertEqual(plugin_main._HARDWARE_TOOL_NAMES, set(tools))
        self.assertNotIn("hardware_inspection_result", plugin_main.CAPABILITY_PROMPT)
        schema = tools["hardware_disk_inspection"]
        self.assertEqual(schema["required"], [])
        self.assertEqual(set(schema["properties"]), {"note", "disk_type", "job_id", "wait_seconds"})
        self.assertEqual(schema["properties"]["wait_seconds"]["maximum"], 30)

    async def test_invalid_poll_never_starts_an_inspection(self):
        with self.temporary_directory() as directory:
            plugin = make_plugin(Path(directory))
            await plugin.initialize()
            event = FakeSubAgentEvent()
            for args in ({"job_id": " "}, {"job_id": "invalid"}, {"wait_seconds": 5}):
                response = await plugin.hardware_disk_inspection(event, **args)
                self.assertRegex(response, "job_id|未找到")
            self.assertEqual(plugin._inspection_jobs, {})

    async def test_inspection_reason_is_not_truncated(self):
        reason = "疑点" * 150
        report = InspectionReport(
            text=f"结论：发现可疑矛盾\n疑点与依据：{reason}",
            verdict="发现可疑矛盾",
        )
        rendered = report.render()
        self.assertIn(reason, rendered)
        self.assertNotIn("…", rendered)

    async def test_disk_inspection_runs_in_background_and_publishes_report(self):
        original_collect_images = plugin_main.collect_images

        async def fake_collect_images(event, ctx, *, limit=3):
            return [FakeImage()]

        plugin_main.collect_images = fake_collect_images
        try:
            with self.temporary_directory() as directory:
                plugin = make_plugin(Path(directory))
                await plugin.initialize()
                inspector = BlockingInspector()
                plugin.inspector = inspector
                event = FakeEvent()

                result = await plugin.hardware_disk_inspection(event)

                self.assertIn("后台分析", result)
                await asyncio.wait_for(inspector.started.wait(), timeout=1)
                self.assertEqual(plugin.ctx.events, [])
                self.assertEqual(plugin.ctx.notices, [])

                inspector.release.set()
                await asyncio.gather(*list(plugin._inspection_tasks.values()))

                self.assertEqual(len(plugin.ctx.events), 1)
                published = plugin.ctx.events[0]
                self.assertEqual(published.session.sid, "webchat:dm:admin")
                self.assertTrue(published.message.message_id.startswith("online_hardware_"))
                self.assertFalse(published.message.is_notice)
                self.assertTrue(published.message.is_mentioned)
                self.assertEqual(published.message.sender.user_id, "system_proactive")
                self.assertEqual(
                    published.message.chain[0].text, plugin_main._INSPECTION_TRIGGER
                )
                self.assertEqual(published._process_strategy, "trigger")
                self.assertEqual(published.supported_elements, ["text", "image"])
                extra = published.message.extra
                self.assertTrue(extra.get(plugin_main._INSPECTION_MARKER))
                prompt = extra[plugin_main._INSPECTION_PROMPT_KEY]
                self.assertIn("未发现明显矛盾", prompt)
                self.assertIn("人设", prompt)
                self.assertEqual(plugin.ctx.notices, [])
                self.assertEqual(plugin.ctx.sent_messages, [])
        finally:
            plugin_main.collect_images = original_collect_images

    async def test_subagent_inspection_returns_job_and_report(self):
        original_collect_images = plugin_main.collect_images

        async def fake_collect_images(event, ctx, *, limit=3):
            return [FakeImage()]

        plugin_main.collect_images = fake_collect_images
        try:
            with self.temporary_directory() as directory:
                plugin = make_plugin(Path(directory))
                await plugin.initialize()
                plugin.inspector = FakeInspector()
                event = FakeSubAgentEvent()

                result = await plugin.hardware_disk_inspection(event)

                self.assertIn("job_id=", result)
                self.assertIn("继续其他查询", result)
                job_id = job_id_from_result(result)
                job = plugin._inspection_jobs[job_id]
                self.assertIsNotNone(job.task)
                await asyncio.wait_for(job.task, timeout=1)

                plugin_main.collect_images = original_collect_images
                other_child = FakeSubAgentEvent(child_sid="subagent:dm:sess_other")
                denied = await plugin.hardware_disk_inspection(other_child, job_id=job_id)
                self.assertIn("不属于当前会话", denied)
                # A later turn in the same child session has no attachment.
                report = await plugin.hardware_disk_inspection(
                    FakeSubAgentEvent(event_id="later"), job_id=job_id
                )

                self.assertEqual(len(plugin._inspection_jobs), 1)
                self.assertTrue(report.startswith("【硬盘图片鉴伪完成】"))
                self.assertIn("未发现明显矛盾", report)
                self.assertIn("返回给调用方", report)
                self.assertNotIn("向用户回复", report)
                self.assertEqual(plugin.ctx.events, [])
                self.assertEqual(plugin.ctx.sent_messages, [])
        finally:
            plugin_main.collect_images = original_collect_images

    async def test_subagent_inspection_result_waits_for_background_task(self):
        original_collect_images = plugin_main.collect_images

        async def fake_collect_images(event, ctx, *, limit=3):
            return [FakeImage()]

        plugin_main.collect_images = fake_collect_images
        try:
            with self.temporary_directory() as directory:
                plugin = make_plugin(Path(directory))
                await plugin.initialize()
                inspector = BlockingInspector()
                plugin.inspector = inspector
                event = FakeSubAgentEvent()

                started = await plugin.hardware_disk_inspection(event)
                job_id = job_id_from_result(started)
                await asyncio.wait_for(inspector.started.wait(), timeout=1)

                pending = await plugin.hardware_disk_inspection(
                    event, job_id=job_id, wait_seconds=0
                )
                self.assertIn("仍在进行中", pending)

                async def release_soon():
                    await asyncio.sleep(0.05)
                    inspector.release.set()

                release_task = asyncio.create_task(release_soon())
                report = await plugin.hardware_disk_inspection(
                    event, job_id=job_id, wait_seconds=2
                )
                await release_task

                self.assertTrue(report.startswith("【硬盘图片鉴伪完成】"))
                self.assertIn("未发现明显矛盾", report)
        finally:
            plugin_main.collect_images = original_collect_images

    async def test_subagent_inspection_reuses_running_job(self):
        original_collect_images = plugin_main.collect_images

        async def fake_collect_images(event, ctx, *, limit=3):
            return [FakeImage()]

        plugin_main.collect_images = fake_collect_images
        try:
            with self.temporary_directory() as directory:
                plugin = make_plugin(Path(directory))
                await plugin.initialize()
                inspector = BlockingInspector()
                plugin.inspector = inspector
                event = FakeSubAgentEvent()

                first = await plugin.hardware_disk_inspection(event)
                second = await plugin.hardware_disk_inspection(event)
                await asyncio.wait_for(inspector.started.wait(), timeout=1)

                self.assertEqual(job_id_from_result(first), job_id_from_result(second))
                self.assertEqual(len(inspector.calls), 1)
                inspector.release.set()
                await next(iter(plugin._inspection_jobs.values())).task
        finally:
            plugin_main.collect_images = original_collect_images

    async def test_inspection_result_rejects_other_session(self):
        original_collect_images = plugin_main.collect_images

        async def fake_collect_images(event, ctx, *, limit=3):
            return [FakeImage()]

        plugin_main.collect_images = fake_collect_images
        try:
            with self.temporary_directory() as directory:
                plugin = make_plugin(Path(directory))
                await plugin.initialize()
                plugin.inspector = FakeInspector()
                child_event = FakeSubAgentEvent()

                started = await plugin.hardware_disk_inspection(child_event)
                job_id = job_id_from_result(started)
                job = plugin._inspection_jobs[job_id]
                await asyncio.wait_for(job.task, timeout=1)

                denied = await plugin.hardware_disk_inspection(
                    FakeEvent(), job_id=job_id
                )

                self.assertIn("不属于当前会话", denied)
        finally:
            plugin_main.collect_images = original_collect_images

    async def test_subagent_inspection_respects_session_capacity(self):
        original_collect_images = plugin_main.collect_images

        async def fake_collect_images(event, ctx, *, limit=3):
            return [FakeImage()]

        plugin_main.collect_images = fake_collect_images
        try:
            with self.temporary_directory() as directory:
                plugin = make_plugin(Path(directory))
                await plugin.initialize()
                inspector = BlockingInspector()
                plugin.inspector = inspector
                events = [
                    FakeSubAgentEvent(event_id=f"subagent-event-{index}")
                    for index in range(3)
                ]

                first = await plugin.hardware_disk_inspection(events[0])
                second = await plugin.hardware_disk_inspection(events[1])
                third = await plugin.hardware_disk_inspection(events[2])

                self.assertIn("job_id=", first)
                self.assertIn("job_id=", second)
                self.assertIn("任务过多", third)
                await asyncio.wait_for(inspector.started.wait(), timeout=1)
                inspector.release.set()
                await asyncio.gather(
                    *(job.task for job in plugin._inspection_jobs.values())
                )
        finally:
            plugin_main.collect_images = original_collect_images

    async def test_terminate_cancels_subagent_inspection_jobs(self):
        original_collect_images = plugin_main.collect_images

        async def fake_collect_images(event, ctx, *, limit=3):
            return [FakeImage()]

        plugin_main.collect_images = fake_collect_images
        try:
            with self.temporary_directory() as directory:
                plugin = make_plugin(Path(directory))
                await plugin.initialize()
                inspector = BlockingInspector()
                plugin.inspector = inspector
                event = FakeSubAgentEvent()

                started = await plugin.hardware_disk_inspection(event)
                job_id = job_id_from_result(started)
                job = plugin._inspection_jobs[job_id]
                await asyncio.wait_for(inspector.started.wait(), timeout=1)

                await plugin.terminate()

                self.assertEqual(plugin._inspection_jobs, {})
                self.assertTrue(job.task.cancelled())
        finally:
            plugin_main.collect_images = original_collect_images

    async def test_expired_inspection_job_is_pruned(self):
        original_collect_images = plugin_main.collect_images

        async def fake_collect_images(event, ctx, *, limit=3):
            return [FakeImage()]

        plugin_main.collect_images = fake_collect_images
        try:
            with self.temporary_directory() as directory:
                plugin = make_plugin(Path(directory))
                await plugin.initialize()
                plugin.inspector = FakeInspector()
                event = FakeSubAgentEvent()

                started = await plugin.hardware_disk_inspection(event)
                job_id = job_id_from_result(started)
                job = plugin._inspection_jobs[job_id]
                await asyncio.wait_for(job.task, timeout=1)
                job.created_at = (
                    plugin_main.time.time()
                    - plugin_main._INSPECTION_JOB_TTL_SECONDS
                    - 1
                )

                expired = await plugin.hardware_disk_inspection(
                    event, job_id=job_id
                )

                self.assertIn("未找到", expired)
                self.assertNotIn(job_id, plugin._inspection_jobs)
        finally:
            plugin_main.collect_images = original_collect_images

    async def test_capability_prompt_is_skipped_without_hardware_tools(self):
        with self.temporary_directory() as directory:
            plugin = make_plugin(Path(directory))
            await plugin.initialize()
            tools_prompt = SimpleNamespace(name="tools", content="基础工具说明")
            request = SimpleNamespace(
                system_prompt=[tools_prompt],
                user_prompt=[],
                tool_set=SimpleNamespace(
                    tools=[SimpleNamespace(name="spawn_agent")]
                ),
            )

            await plugin.inject_capability_prompt(FakeEvent(), request)

            self.assertEqual(tools_prompt.content, "基础工具说明")

    async def test_capability_prompt_hook_runs_after_tool_filtering(self):
        core_plugin = sys.modules["core.plugin"]
        self.assertEqual(core_plugin.hook_priorities, [-110])

    async def test_inspection_notification_prompt_is_injected_for_model(self):
        with self.temporary_directory() as directory:
            plugin = make_plugin(Path(directory))
            await plugin.initialize()
            tools_prompt = SimpleNamespace(name="tools", content="基础工具说明")
            user_prompt = []
            request = SimpleNamespace(
                system_prompt=[tools_prompt],
                user_prompt=user_prompt,
                tool_set=SimpleNamespace(
                    tools=[SimpleNamespace(name="hardware_disk_inspection")]
                ),
            )
            notification = SimpleNamespace(
                extra={
                    plugin_main._INSPECTION_MARKER: "online_hardware_task",
                    plugin_main._INSPECTION_PROMPT_KEY: "报告完成，请按人设回复。",
                }
            )
            event = SimpleNamespace(extra={}, messages=[notification])

            await plugin.inject_capability_prompt(event, request)

            self.assertEqual(len(user_prompt), 1)
            self.assertEqual(user_prompt[0].content, "报告完成，请按人设回复。")
            self.assertEqual(user_prompt[0].name, "online_hardware_inspection")
            self.assertFalse(user_prompt[0].persist)

    async def test_inspection_publish_failure_falls_back_to_text(self):
        original_collect_images = plugin_main.collect_images

        async def fake_collect_images(event, ctx, *, limit=3):
            return [FakeImage()]

        plugin_main.collect_images = fake_collect_images
        try:
            with self.temporary_directory() as directory:
                plugin = make_plugin(Path(directory))
                await plugin.initialize()
                plugin.inspector = BlockingInspector()
                plugin.ctx.publish_supported = False
                event = FakeEvent()

                await plugin.hardware_disk_inspection(event)
                plugin.inspector.release.set()
                await asyncio.gather(*list(plugin._inspection_tasks.values()))

                self.assertEqual(plugin.ctx.events, [])
                self.assertEqual(len(plugin.ctx.sent_messages), 1)
                sid, chain = plugin.ctx.sent_messages[0]
                self.assertEqual(sid, "webchat:dm:admin")
                self.assertIn("未发现明显矛盾", chain[0].text)
                self.assertNotIn("人设", chain[0].text)
        finally:
            plugin_main.collect_images = original_collect_images

    async def test_warranty_brands_use_canonical_ids_without_aliases(self):
        with self.temporary_directory() as directory:
            plugin = make_plugin(Path(directory))

            self.assertEqual(
                set(plugin.providers),
                {"western_digital", "toshiba", "sandisk", "ymtc"},
            )
            self.assertEqual(plugin._resolve_brand("western_digital"), "western_digital")
            self.assertIsNone(plugin._resolve_brand("西数"))
            self.assertIsNone(plugin._resolve_brand("WD"))
            self.assertIsNone(plugin._resolve_brand("希捷"))
            self.assertIsNone(plugin._resolve_brand("seagate"))

    async def test_schema_has_no_brand_alias_config(self):
        schema_path = Path(__file__).resolve().parents[1] / "schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))

        self.assertNotIn("warranty_brand_aliases", schema)
        self.assertNotIn("seagate", json.dumps(schema, ensure_ascii=False).lower())
        self.assertNotIn("vision_fail_message", schema)

    async def test_capability_prompt_leaves_replies_to_model_persona(self):
        self.assertIn("不直接面向用户", plugin_main.CAPABILITY_PROMPT)
        self.assertIn("由调用方决定如何呈现", plugin_main.CAPABILITY_PROMPT)
        self.assertIn("先向用户追问", plugin_main.CAPABILITY_PROMPT)
        self.assertIn("超出范围不要调用工具", plugin_main.CAPABILITY_PROMPT)
        self.assertNotIn("希捷", plugin_main.CAPABILITY_PROMPT)

    async def test_warranty_missing_brand_asks_model_to_follow_up(self):
        with self.temporary_directory() as directory:
            plugin = make_plugin(Path(directory), vision_enabled=False)
            await plugin.initialize()

            result = await plugin.hardware_warranty_check(
                FakeEvent("帮我查一下质保"), serial="WXA1A12345678"
            )

            self.assertIn("缺少品牌", result)
            self.assertIn("未开始查询", result)
            self.assertIn("向用户确认品牌", result)

    async def test_vision_failure_result_is_left_for_model_to_reply(self):
        with self.temporary_directory() as directory:
            plugin = make_plugin(Path(directory))
            result = plugin._vision_failure("未能从图片中识别出品牌和序列号")
            self.assertEqual(result, "图片识别失败：未能从图片中识别出品牌和序列号。")

    async def test_capability_prompt_is_appended_to_tools_prompt(self):
        with self.temporary_directory() as directory:
            plugin = make_plugin(Path(directory))
            await plugin.initialize()
            tools_prompt = SimpleNamespace(name="tools", content="基础工具说明")
            request = SimpleNamespace(
                system_prompt=[tools_prompt],
                tool_set=SimpleNamespace(
                    tools=[SimpleNamespace(name="hardware_warranty_check")]
                ),
            )

            await plugin.inject_capability_prompt(FakeEvent(), request)

            self.assertIn("基础工具说明", tools_prompt.content)
            self.assertIn("hardware_warranty_check", tools_prompt.content)


if __name__ == "__main__":
    unittest.main()
