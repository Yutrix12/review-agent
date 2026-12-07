"""The one place the LLM is called.

Local Ollama only for now (see README). Every call is logged to llm_calls.jsonl with its
prompt size, token counts and time, and responses are cached on disk by a hash of the
model, options, prompts and schema, so re-scoring or re-reporting a run costs nothing.
Cache hits are logged too, with cached=true and the token counts of the original call.

To add an API provider later, implement the same `chat` signature in another class.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import ollama

from review_eval.models import LLMCall


@dataclass
class LLMSettings:
    host: str = "http://localhost:11434"
    model: str = "qwen3:8b"
    think: bool | None = False  # None: don't send the option (models without a thinking mode)
    temperature: float = 0.0
    num_ctx: int = 8192
    num_predict: int = 2048
    timeout_s: int = 300
    seed: int = 42


@dataclass
class ChatResult:
    data: dict[str, Any] | None  # parsed JSON, or None if the call failed
    call: LLMCall


@dataclass
class OllamaClient:
    settings: LLMSettings
    cache_dir: Path
    log_path: Path
    use_cache: bool = True
    calls: list[LLMCall] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._client = ollama.Client(host=self.settings.host, timeout=self.settings.timeout_s)

    def check_ready(self) -> None:
        """Fail early with a clear message if Ollama or the model is missing."""
        try:
            names = {m.model for m in self._client.list().models}
        except Exception as exc:  # connection errors come in several types
            raise SystemExit(f"Cannot reach Ollama at {self.settings.host}: {exc}") from exc
        if self.settings.model not in names:
            raise SystemExit(
                f"Model {self.settings.model!r} is not installed. Run: ollama pull {self.settings.model}"
            )

    def _options(self) -> dict[str, Any]:
        s = self.settings
        return {"temperature": s.temperature, "seed": s.seed, "num_ctx": s.num_ctx, "num_predict": s.num_predict}

    def chat(self, stage: str, case_id: str, system: str, user: str, schema: dict[str, Any]) -> ChatResult:
        """One structured call. If the reply was cut off at the output limit (small models
        sometimes repeat a sentence until they hit it), retry once with another seed."""
        result = self._chat_once(stage, case_id, system, user, schema, attempt=1)
        if result.data is None and result.call.output_tokens >= self.settings.num_predict:
            result = self._chat_once(stage, case_id, system, user, schema, attempt=2)
        return result

    def _chat_once(
        self, stage: str, case_id: str, system: str, user: str, schema: dict[str, Any], attempt: int
    ) -> ChatResult:
        options = self._options()
        options["seed"] = self.settings.seed + 1000 * (attempt - 1)
        key_material = json.dumps(
            {"model": self.settings.model, "think": self.settings.think, "options": options,
             "system": system, "user": user, "schema": schema},
            sort_keys=True,
        )
        prompt_sha = hashlib.sha256(key_material.encode("utf-8")).hexdigest()
        cache_file = self.cache_dir / f"{prompt_sha}.json"
        call = LLMCall(
            stage=stage, case_id=case_id, model=self.settings.model, prompt_sha256=prompt_sha,
            prompt_chars=len(system) + len(user), attempt=attempt,
        )
        if self.use_cache and cache_file.exists():
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            call.cached = True
            call.prompt_tokens = cached["prompt_tokens"]
            call.output_tokens = cached["output_tokens"]
            call.duration_s = cached["duration_s"]
            return self._finish(call, cached["content"])

        start = time.perf_counter()
        try:
            resp = self._client.chat(
                model=self.settings.model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                format=schema,
                options=options,
                think=self.settings.think,
            )
        except Exception as exc:  # network, timeout, server errors
            call.duration_s = time.perf_counter() - start
            call.ok = False
            call.error = f"{type(exc).__name__}: {exc}"[:500]
            self._log(call)
            return ChatResult(None, call)
        call.duration_s = time.perf_counter() - start
        call.prompt_tokens = int(resp.prompt_eval_count or 0)
        call.output_tokens = int(resp.eval_count or 0)
        content = resp.message.content or ""
        cache_file.write_text(
            json.dumps({"content": content, "prompt_tokens": call.prompt_tokens,
                        "output_tokens": call.output_tokens, "duration_s": call.duration_s}),
            encoding="utf-8",
        )
        return self._finish(call, content)

    def _finish(self, call: LLMCall, content: str) -> ChatResult:
        try:
            data = json.loads(content)
            if not isinstance(data, dict):
                raise ValueError("response is not a JSON object")
        except ValueError as exc:
            call.ok = False
            call.error = f"invalid JSON: {exc}"[:500]
            self._log(call)
            return ChatResult(None, call)
        self._log(call)
        return ChatResult(data, call)

    def _log(self, call: LLMCall) -> None:
        self.calls.append(call)
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(call.model_dump_json() + "\n")
