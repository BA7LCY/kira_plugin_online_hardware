from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Iterable

from core.chat.message_elements import Image
from core.provider import LLMRequest


def normalize_model_refs(value) -> list[str]:
    """Normalize a model selector while preserving fallback order."""
    if isinstance(value, str):
        value = value.replace(";", ",").split(",")
    if not isinstance(value, Iterable):
        return []

    result: list[str] = []
    for item in value:
        model_ref = str(item or "").strip()
        if model_ref and model_ref not in result:
            result.append(model_ref)
    return result


@dataclass(frozen=True)
class VisionAttempt:
    model_ref: str
    error: str


class VisionProviderError(RuntimeError):
    """Raised after every configured vision model has failed."""

    def __init__(self, attempts: list[VisionAttempt]):
        super().__init__("视觉模型调用失败")
        self.attempts = attempts


class VisionClient:
    """KiraAI-native vision calls with ordered model fallback."""

    def __init__(self, ctx, model_refs: Iterable[str], *, timeout_seconds: float = 60, logger=None):
        self.ctx = ctx
        self.model_refs = normalize_model_refs(model_refs)
        self.timeout_seconds = max(0.0, float(timeout_seconds))
        self.logger = logger

    async def complete(self, prompt: str, image: Image) -> str:
        attempts: list[VisionAttempt] = []
        refs = self.model_refs or [""]
        for index, model_ref in enumerate(refs, start=1):
            label = model_ref or "default_vlm"
            self._log(
                "info",
                "[online_hardware] vision try model=%s attempt=%d/%d timeout=%ss",
                label,
                index,
                len(refs),
                self.timeout_seconds or "off",
            )
            try:
                client = self._client(model_ref)
                if client is None:
                    raise RuntimeError("model unavailable")
                data_url = await image.to_data_url()
                request = LLMRequest(
                    messages=[
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "image_url",
                                    "image_url": {"url": data_url, "detail": "high"},
                                },
                                {"type": "text", "text": prompt},
                            ],
                        }
                    ]
                )
                call = client.chat(request)
                if self.timeout_seconds > 0:
                    response = await asyncio.wait_for(call, timeout=self.timeout_seconds)
                else:
                    response = await call
                text = str(getattr(response, "text_response", "") or "").strip()
                if not text:
                    raise RuntimeError("empty response")
                return text
            except asyncio.TimeoutError:
                error = f"timeout after {self.timeout_seconds:g}s"
            except Exception as exc:
                error = str(exc).strip() or exc.__class__.__name__

            attempts.append(VisionAttempt(model_ref=label, error=error))
            self._log(
                "warning",
                "[online_hardware] vision failed model=%s error=%s",
                label,
                error,
            )

        raise VisionProviderError(attempts)

    def _client(self, model_ref: str):
        if not model_ref:
            return self.ctx.provider_mgr.get_default_vlm()
        return self.ctx.get_llm_client(model_uuid=model_ref)

    def _log(self, level: str, message: str, *args):
        method = getattr(self.logger, level, None)
        if callable(method):
            method(message, *args)
