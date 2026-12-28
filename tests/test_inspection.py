from __future__ import annotations

import hashlib
import io
import json
import unittest
from unittest.mock import patch

from kira_plugin_online_hardware.hardware_inspection import (
    HardwareInspector,
    build_inspection_prompt,
    parse_response,
)


class InspectionTests(unittest.TestCase):
    def test_hdd_uses_historical_prompt_and_ssd_uses_its_own_rules(self):
        hdd = build_inspection_prompt("hdd")
        self.assertIn("你是机械硬盘图片分析助手", hdd)
        self.assertEqual(
            hashlib.sha256(hdd.encode("utf-8")).hexdigest(),
            "67468c675e17a79910f029f0f62236ca21134dce4edc9e59e6be10ad8c50c3e9",
        )
        self.assertIn("两个以上相互独立的证据风险", hdd)
        self.assertIn("没有获得参考图片就不能声称完成双图模具比对", hdd)
        self.assertNotIn("固态硬盘（SSD）鉴伪专家", hdd)

        ssd = build_inspection_prompt("ssd")
        self.assertIn("数据中心硬件工程师与固态硬盘（SSD）鉴伪专家", ssd)
        self.assertIn("先提取再检索", ssd)
        self.assertIn("PN / Model / Capacity 三码校验", ssd)
        self.assertIn("密集排布矩形镀金测试焊盘", ssd)
        self.assertIn("固定孔两侧焊盘", ssd)
        self.assertIn("同型号、同容量、同面参考图", ssd)
        self.assertIn("公开检索不得使用 SN", ssd)
        self.assertIn("### 1. 鉴定结论：", ssd)
        self.assertIn("### 4. 【最终判定与建议】", ssd)
        self.assertNotIn("机械硬盘图片分析助手", ssd)

    def test_back_only_checks_apply_to_ssd_and_auto_but_not_hdd(self):
        marker = "仅有背面照片时的专项核验"
        self.assertNotIn(marker, build_inspection_prompt("hdd"))
        for kind in ("auto", "ssd", "m2_ssd", "sata_ssd", "enterprise_ssd"):
            with self.subTest(kind=kind):
                prompt = build_inspection_prompt(kind)
                self.assertEqual(prompt.count(marker), 1)
                checks = prompt.split(marker)[1].split("5. **疑点降级")[0]
                self.assertIn("公版 PCB 与测试焊盘拓扑", checks)
                self.assertIn("背标印刷", checks)
                self.assertIn("认证标志", checks)
                self.assertIn("不凭背面判真", checks)

    def test_known_ssd_types_receive_only_relevant_form_rules(self):
        forms = {
            "m2_ssd": "M.2 形态补充",
            "sata_ssd": "2.5 英寸 SATA 形态补充",
            "enterprise_ssd": "企业级形态补充",
        }
        for kind, marker in forms.items():
            with self.subTest(kind=kind):
                prompt = build_inspection_prompt(kind)
                self.assertIn(marker, prompt)
                for other in set(forms.values()) - {marker}:
                    self.assertNotIn(other, prompt)
                self.assertIn("固态硬盘（SSD）鉴伪专家", prompt)
                self.assertNotIn("机械硬盘图片分析助手", prompt)

    def test_auto_includes_both_templates_and_invalid_type_falls_back_to_auto(self):
        auto = build_inspection_prompt()
        self.assertEqual(build_inspection_prompt("not_a_type"), auto)
        self.assertIn("先按原图判断这是 HDD 还是 SSD", auto)
        self.assertIn("你是机械硬盘图片分析助手", auto)
        self.assertIn("数据中心硬件工程师与固态硬盘（SSD）鉴伪专家", auto)
        self.assertIn("先提取再检索", auto)

    def test_ssd_markdown_report_preserves_all_four_sections(self):
        for verdict in ("原厂真盘", "高度疑似假盘", "疑似翻新改标", "信息不足无法定论"):
            with self.subTest(verdict=verdict):
                text = (
                    f"### 1. **鉴定结论：【{verdict}】**\n\n"
                    "已核对图中可见信息。\n\n"
                    "### 2. 关键信息提取与联网核验摘要\n* **识别型号与容量**：TEST 2TB\n"
                    "### 3. 核心核验点拆解\n* **PCB 与元器件特征**：双排焊盘\n"
                    "### 4. 【最终判定与建议】\n核对固件版本。"
                )
                placeholder = '<Image src="image_agent_tag_123" alt="参考图" />'
                message = {
                    "content": (
                        f"{text}\n<Carousel>\n  {placeholder}\n</Carousel>\n"
                        f"{placeholder}\n### Web search queries: ignored"
                    )
                }
                reply = {"choices": [{"finish_reason": "stop", "message": message}]}
                report = parse_response(reply, "chat_completions")
                self.assertEqual(report.verdict, verdict)
                self.assertEqual(report.reason(), "已核对图中可见信息。")
                self.assertEqual(report.render(), text)

    def test_ssd_template_and_unrecognized_answers_are_not_verdicts(self):
        for value in (
            "原厂真盘 / 高度疑似假盘",
            "原厂真盘】 / 【疑似翻新改标",
            "保证全新",
        ):
            text = f"### 1. 鉴定结论：【{value}】\n### 4. 【最终判定与建议】\n原厂真盘"
            reply = {
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": text}],
                    }
                ]
            }
            report = parse_response(reply)
            self.assertFalse(report.verdict)
            self.assertNotIn("原厂真盘", report.render())

    def test_both_api_modes_send_one_routed_request_and_keep_report_sections(self):
        image = "data:image/png;base64,iVBORw0KGgo="
        text = (
            "结论：发现可疑矛盾\n主要信息：M.2 SSD，型号：TEST_01\n"
            "**疑点与依据：**\n- 图 1 标称 2 TB\n- 图 2 同型号标称 1 TB\n"
            "未能核实：实际容量\n复核建议：先备份，只在空盘写入验证\n"
            "资料来源：https://example.org/test_01#spec\nWeb search queries: ignored"
        )
        for mode in ("responses", "chat/completions"):
            with self.subTest(mode=mode):
                client = HardwareInspector(
                    f"https://example.org/v1/{mode}", "test", "test"
                )
                if mode == "responses":
                    content = [{"type": "output_text", "text": text}]
                    reply = {"output": [{"type": "message", "content": content}]}
                    key, search = "input", "google_search"
                else:
                    reply = {
                        "choices": [
                            {"finish_reason": "stop", "message": {"content": text}}
                        ]
                    }
                    key, search = "messages", "web_search"
                with patch(
                    "urllib.request.urlopen",
                    return_value=io.BytesIO(json.dumps(reply).encode()),
                ) as send:
                    report = client.analyze_sync([image], "查容量", disk_type="m2_ssd")
                send.assert_called_once()
                payload = json.loads(send.call_args.args[0].data)
                self.assertEqual(payload["tools"], [{"type": search}])
                prompt, photo = payload[key][0]["content"]
                self.assertEqual(
                    prompt["text"], build_inspection_prompt("m2_ssd", "查容量")
                )
                self.assertIn(image, json.dumps(photo))
                self.assertEqual(
                    report.reason(), "图 1 标称 2 TB；图 2 同型号标称 1 TB"
                )
                rendered = report.render()
                self.assertTrue(rendered.startswith("结论：发现可疑矛盾"))
                self.assertIn("TEST_01", rendered)
                self.assertIn("未能核实：实际容量", rendered)
                self.assertIn("复核建议：先备份，只在空盘写入验证", rendered)
                self.assertIn("https://example.org/test_01#spec", rendered)
                self.assertNotIn("ignored", rendered)

    def test_search_call_count_is_independent_from_citations(self):
        text = (
            "结论：未发现明显矛盾\n主要信息：HDD，型号 TEST-1\n"
            "疑点与依据：未发现明显矛盾\n未能核实：无\n复核建议：无\n资料来源：厂商规格"
        )
        reply = {
            "status": "completed",
            "output": [
                {
                    "type": "web_search_call",
                    "id": "search_1",
                    "action": {"query": "TEST-1 specs"},
                },
                {
                    "type": "web_search_call",
                    "id": "search_2",
                    "action": {"query": "TEST-1 manual"},
                },
                {"type": "message", "content": [{"type": "output_text", "text": text}]},
            ],
        }
        report = parse_response(reply)
        self.assertEqual(report.search_call_count, 2)
        self.assertEqual(report.sources, [])

    def test_unrecognized_verdict_does_not_pass_through_as_authentication(self):
        message = {"content": "结论：保证全新\n疑点与依据：绝对正品"}
        reply = {"choices": [{"finish_reason": "stop", "message": message}]}
        rendered = parse_response(reply, "chat_completions").render()
        self.assertIn("结论：证据不足", rendered)
        self.assertNotIn("绝对正品", rendered)
