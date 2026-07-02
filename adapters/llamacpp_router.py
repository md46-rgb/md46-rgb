"""
Llama.cpp / llama-cpp-python adapter for 2ndBrain.

Requires: pip install llama-cpp-python

Usage:
    router = LlamaCppRouter(model_path="/path/to/ggml-model.bin")
    await router.route_generate(prompt)
"""
import asyncio
from typing import Any, Optional
from concurrent.futures import ThreadPoolExecutor

try:
    from llama_cpp import Llama
except Exception as exc:
    Llama = None  # duck-typed fallback; ensure package installed

class LlamaCppRouter:
    def __init__(self, model_path: str, n_ctx: int = 2048, num_threads: Optional[int] = None):
        if Llama is None:
            raise RuntimeError("llama_cpp not available. Install llama-cpp-python.")
        self.model_path = model_path
        self.n_ctx = n_ctx
        # Create Llama instance (sync)
        self._llm = Llama(model_path=str(model_path), n_ctx=n_ctx, n_threads=(num_threads or 4))
        # Use a threadpool to avoid blocking the event loop
        self._executor = ThreadPoolExecutor(max_workers=1)

    async def route_generate(self, prompt: str, task_type: str = "code_generation", max_tokens: int = 1024, temperature: float = 0.2) -> str:
        """
        Async wrapper that calls the sync llama-cpp-python API in a thread.
        Returns raw text output (string).
        """
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, self._sync_generate, prompt, max_tokens, temperature)

    def _sync_generate(self, prompt: str, max_tokens: int, temperature: float) -> str:
        """
        Synchronous call to llama-cpp-python. Adapt to API variations if necessary.
        """
        # llama-cpp-python: Llama.create_completion(...) returns dict with choices[*]["text"]
        try:
            resp = self._llm.create_completion(
                prompt=prompt,
                max_tokens=max_tokens,
                temperature=temperature,
                top_p=0.95,
                repeat_penalty=1.1,
                stop=None,
            )
            # extract text
            if isinstance(resp, dict):
                choices = resp.get("choices") or []
                if choices:
                    text = "".join(c.get("text", "") for c in choices)
                    return text
            # If API differs, fallback to str(resp)
            return str(resp)
        except Exception as exc:
            raise RuntimeError(f"Local Llama generation failed: {exc}")