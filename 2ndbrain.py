"""
2ndBrain - Web-Only Autonomous Agent (safe-by-default)

This module implements a web-only, API-free autonomous agent scaffold named 2ndBrain that:
- Retrieves context by scraping public HTML (DuckDuckGo, GitHub raw pages, StackOverflow search)
- Builds an internal RAG context and prompts an injected local `router` for code generation
- Extracts and sanitizes fenced code blocks, stages artifacts, and enforces human approval for deploy
- Uses a pluggable `persistence` interface for logging and deployment

Provide a local model router implementation (e.g., llama-cpp-python adapter) and a secure persistence/deploy implementation.
"""
from __future__ import annotations
import re
import json
import logging
import os
import asyncio
import shutil
import time
import tempfile
from dataclasses import dataclass, field
from typing import Any, Optional, List, Tuple, Dict
from pathlib import Path
import httpx
from bs4 import BeautifulSoup
import hashlib
import subprocess

# Minimal logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("2ndBrain")

# Configurable constants
DUCKDUCKGO_HTML_ENDPOINT = "https://html.duckduckgo.com/html/"
SCRAPE_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
SCRAPE_TIMEOUT_SECONDS = 15.0
SCRAPE_DEFAULT_MAX_RESULTS = 5
MAX_CODE_BYTES = 300_000  # 300 KB hard cap on extracted code blob
BASE_DEPLOY_DIR = Path("/tmp/2ndbrain_deploy")
CACHE_DIR = Path.home() / ".2ndbrain_cache"
CACHE_TTL_SECONDS = 60 * 60 * 24  # 24 hours

# Fenced code extraction
FENCED_CODE_RE = re.compile(r"```(?:[a-zA-Z0-9+#-_.]*)?\s*\n(.*?)\n```", re.IGNORECASE | re.DOTALL)

# Dangerous checks (byte patterns)
DANGEROUS_PATTERNS = [
    rb"\bsubprocess\b",
    rb"\bos\.system\b",
    rb"\bPopen\b",
    rb"\beval\b",
    rb"\bexec\b",
    rb"import\s+ctypes",
    rb"import\s+ffi",
    rb"open\(.+['\"]/dev/zero",
    rb"socket\.",
]

# License / attribution heuristics
LICENSE_MARKERS = [
    "mit license",
    "apache license",
    "bsd license",
    "gpl",
    "licensed under",
    "copyright",
]

# Ensure cache exists
CACHE_DIR.mkdir(parents=True, exist_ok=True)
BASE_DEPLOY_DIR.mkdir(parents=True, exist_ok=True)


@dataclass
class WorkflowResult:
    success: bool
    target_file_path: str
    deploy_message: str = ""
    research_snippets: List[str] = field(default_factory=list)
    error: Optional[str] = None
    warnings: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)


class WebOnlyRetriever:
    """Scrapes multiple public sources without using APIs."""

    def __init__(self, client: Optional[httpx.AsyncClient] = None):
        self.client = client or httpx.AsyncClient(timeout=SCRAPE_TIMEOUT_SECONDS, headers={"User-Agent": SCRAPE_USER_AGENT})

    async def close(self):
        try:
            await self.client.aclose()
        except Exception:
            pass

    async def _cache_get(self, key: str) -> Optional[str]:
        path = CACHE_DIR / f"{key}.json"
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if time.time() - data.get("_ts", 0) > CACHE_TTL_SECONDS:
                path.unlink(missing_ok=True)
                return None
            return data.get("content")
        except Exception:
            return None

    async def _cache_set(self, key: str, content: str):
        path = CACHE_DIR / f"{key}.json"
        data = {"_ts": time.time(), "content": content}
        path.write_text(json.dumps(data), encoding="utf-8")

    def _key_for(self, value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    async def search_duckduckgo(self, query: str, max_results: int = SCRAPE_DEFAULT_MAX_RESULTS) -> List[Tuple[str, str]]:
        cache_key = self._key_for("ddg:" + query)
        cached = await self._cache_get(cache_key)
        if cached:
            try:
                return json.loads(cached)
            except Exception:
                pass

        params = {"q": query}
        snippets = []
        try:
            resp = await self.client.get(DUCKDUCKGO_HTML_ENDPOINT, params=params, follow_redirects=True)
            if resp.status_code != 200:
                return []
            soup = BeautifulSoup(resp.text, "html.parser")
            results = soup.select(".result")[:max_results]
            for r in results:
                title_el = r.select_one(".result__a")
                snippet_el = r.select_one(".result__snippet") or r.select_one(".result__body")
                link = title_el["href"] if title_el and title_el.has_attr("href") else ""
                title = title_el.get_text(strip=True) if title_el else ""
                snippet = snippet_el.get_text(separator=" ", strip=True) if snippet_el else ""
                combined = (title, f"{snippet} {link}".strip())
                snippets.append(combined)
            await self._cache_set(cache_key, json.dumps(snippets))
            return snippets
        except Exception:
            return []

    async def fetch_github_raw(self, raw_url: str) -> Optional[str]:
        cache_key = self._key_for("ghraw:" + raw_url)
        cached = await self._cache_get(cache_key)
        if cached:
            return cached

        try:
            if "github.com" in raw_url and not raw_url.startswith("https://raw.githubusercontent.com"):
                parts = raw_url.split("github.com/")[-1].split("/")
                try:
                    owner, repo, blob_word, branch = parts[0], parts[1], parts[2], parts[3]
                    if blob_word == "blob":
                        rest = "/".join(parts[4:])
                        raw_url = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{rest}"
                except Exception:
                    pass
            resp = await self.client.get(raw_url, follow_redirects=True)
            if resp.status_code == 200:
                text = resp.text
                await self._cache_set(cache_key, text)
                return text
            return None
        except Exception:
            return None

    async def fetch_stackoverflow_search(self, query: str, max_results: int = 3) -> List[Tuple[str, str]]:
        cache_key = self._key_for("so:" + query)
        cached = await self._cache_get(cache_key)
        if cached:
            try:
                return json.loads(cached)
            except Exception:
                pass

        url = "https://stackoverflow.com/search"
        snippets = []
        try:
            resp = await self.client.get(url, params={"q": query}, follow_redirects=True)
            if resp.status_code != 200:
                return []
            soup = BeautifulSoup(resp.text, "html.parser")
            items = soup.select(".question-summary .result-link a")[:max_results]
            for a in items:
                title = a.get_text(strip=True)
                link = "https://stackoverflow.com" + a["href"]
                snippet = ""
                snippets.append((title, f"{snippet} {link}".strip()))
            await self._cache_set(cache_key, json.dumps(snippets))
            return snippets
        except Exception:
            return []

    async def fetch_generic_page_text(self, url: str) -> Optional[str]:
        try:
            resp = await self.client.get(url, follow_redirects=True)
            if resp.status_code != 200:
                return None
            soup = BeautifulSoup(resp.text, "html.parser")
            for t in soup(["script", "style", "noscript", "iframe"]):
                t.decompose()
            text = soup.get_text(separator="\n")
            text = "\n".join([line.strip() for line in text.splitlines() if line.strip()])
            if len(text.encode("utf-8")) > 200_000:
                text = text[:200_000]
            return text
        except Exception:
            return None


class SecondBrain:
    def __init__(self, router: Any, persistence: Any, retriever: Optional[WebOnlyRetriever] = None):
        self.router = router
        self.persistence = persistence
        self.retriever = retriever or WebOnlyRetriever()
        self._human_approval_required = True

    async def close(self):
        await self.retriever.close()

    async def aggregate_research(self, directive: str, breadth: int = 3) -> List[str]:
        logger.info("Starting multi-source research (query suppressed in logs for privacy)")
        snippets: List[str] = []
        ddg = await self.retriever.search_duckduckgo(directive, max_results=breadth)
        for title, snippet in ddg:
            snippets.append(f"{title}\n{snippet}")
        so = await self.retriever.fetch_stackoverflow_search(directive, max_results=max(2, breadth-1))
        for title, link in so:
            snippets.append(f"{title}\n{link}")
        gh_candidates = await self.retriever.search_duckduckgo(f"site:github.com {directive}", max_results=2)
        for title, snippet in gh_candidates:
            urls = re.findall(r"https?://[^\s]+github[^\s]+", snippet)
            for u in urls[:2]:
                raw = await self.retriever.fetch_github_raw(u)
                if raw:
                    snippets.append(f"GitHub snippet from {u}:\n{raw[:9000]}")
        seen = set()
        compact = []
        for s in snippets:
            key = hashlib.sha256(s.encode("utf-8")).hexdigest()
            if key not in seen:
                compact.append(s)
                seen.add(key)
        logger.info("Research aggregation completed: %d unique snippets", len(compact))
        return compact[: (breadth * 3)]

    def _build_prompt(self, directive: str, snippets: List[str], constraints: Optional[str] = None) -> str:
        context = "\n---\n".join(snippets[:10]) if snippets else "(no external context found)"
        constraints_block = constraints or (
            "Constraints: Produce a single file implementing the task. Do not call external network at runtime. "
            "Include inline comments and simple unit tests (if applicable)."
        )
        prompt = (
            "You are an expert software engineer and coder. Using only the provided context, write a single "
            "production-ready file that implements the Task Directive. The output MUST be a single fenced code block "
            "containing the entire file contents and nothing else.\n\n"
            f"{constraints_block}\n\n"
            f"--- EXTERNAL CONTEXT (RAG) ---\n{context}\n--- END CONTEXT ---\n\n"
            f"Task Directive: {directive}\n\n"
            "End of instruction."
        )
        return prompt

    def _extract_fenced_code(self, model_output: str) -> Optional[str]:
        m = FENCED_CODE_RE.search(model_output)
        if not m:
            return None
        code = m.group(1).strip()
        if not code:
            return None
        b = code.encode("utf-8", errors="replace")
        if len(b) > MAX_CODE_BYTES:
            logger.warning("Extracted code exceeds MAX_CODE_BYTES")
            return None
        if b"\x00" in b:
            logger.warning("Extracted code contains NUL bytes")
            return None
        low = b.lower()
        for pat in DANGEROUS_PATTERNS:
            if re.search(pat, low):
                logger.warning("Extracted code appears to contain dangerous pattern: %s", pat)
                return None
        return code

    def _detect_license_or_attribution(self, text: str) -> List[str]:
        found = []
        low = text.lower()
        for marker in LICENSE_MARKERS:
            if marker in low:
                found.append(marker)
        return found

    def _validate_and_sanitize_code(self, code: str) -> Tuple[bool, List[str]]:
        warnings = []
        b = code.encode("utf-8", errors="replace")
        if len(b) > MAX_CODE_BYTES:
            return False, ["code_too_large"]
        low = b.lower()
        for pat in DANGEROUS_PATTERNS:
            if re.search(pat, low):
                warnings.append("dangerous_pattern_detected")
                return False, warnings
        lic = self._detect_license_or_attribution(code)
        if lic:
            warnings.append("license_marker_found:" + ",".join(lic))
        return True, warnings

    def _validate_target_path(self, target_file_path: str) -> Path:
        if not target_file_path or not isinstance(target_file_path, str):
            raise ValueError("Invalid target_file_path")
        candidate = Path(target_file_path)
        if not candidate.is_absolute():
            candidate = BASE_DEPLOY_DIR.joinpath(candidate)
        try:
            resolved = candidate.resolve(strict=False)
            base_resolved = BASE_DEPLOY_DIR.resolve(strict=False)
        except Exception as exc:
            raise ValueError(f"path resolution error: {exc}")
        try:
            resolved.relative_to(base_resolved)
        except Exception:
            raise ValueError("target path escapes allowed base directory")
        if len(resolved.name) > 255:
            raise ValueError("filename too long")
        return resolved

    async def synthesize(self, directive: str, target_file_path: str, research_online: bool = True) -> WorkflowResult:
        logger.info("Synthesizing artifact (human approval required for deploy)")
        try:
            resolved_target = self._validate_target_path(target_file_path)
        except Exception as exc:
            return WorkflowResult(success=False, target_file_path=target_file_path, error=f"path validation: {exc}")

        research_snippets = []
        if research_online:
            try:
                research_snippets = await self.aggregate_research(directive)
            except Exception as exc:
                logger.warning("Research failed: %s", exc)
                research_snippets = []

        prompt = self._build_prompt(directive, research_snippets)
        try:
            generation_text = await self.router.route_generate(prompt, task_type="code_generation")
        except Exception as exc:
            return WorkflowResult(success=False, target_file_path=str(resolved_target), error=f"inference_error: {exc}")

        extracted = self._extract_fenced_code(generation_text)
        if not extracted:
            return WorkflowResult(success=False, target_file_path=str(resolved_target), error="no_safe_fenced_code_extracted")

        ok, warnings = self._validate_and_sanitize_code(extracted)
        if not ok:
            return WorkflowResult(success=False, target_file_path=str(resolved_target), error="code_failed_validation", warnings=warnings)

        formatted_code = extracted
        try:
            formatted_code = self._format_code_with_black_if_available(formatted_code)
        except Exception:
            warnings.append("formatting_failed_or_unavailable")

        try:
            resolved_target.parent.mkdir(parents=True, exist_ok=True)
            tmp = resolved_target.with_suffix(resolved_target.suffix + ".staging")
            tmp.write_text(formatted_code, encoding="utf-8")
        except Exception as exc:
            return WorkflowResult(success=False, target_file_path=str(resolved_target), error=f"writing_staging_failed: {exc}")

        test_results = {}
        try:
            test_results = self._run_tests_in_sandbox_if_possible(formatted_code)
        except Exception as exc:
            warnings.append("test_execution_failed:" + str(exc))

        try:
            wal = {
                "action": "synthesize_staging",
                "target": str(resolved_target),
                "snippet_count": len(research_snippets),
                "warnings": warnings,
                "tests": test_results,
            }
            if hasattr(self.persistence, "append_log"):
                self.persistence.append_log(json.dumps(wal))
        except Exception:
            logger.warning("WAL logging failed (non-fatal)")

        return WorkflowResult(
            success=True,
            target_file_path=str(resolved_target),
            deploy_message="staged",
            research_snippets=research_snippets,
            warnings=warnings,
            metadata={"tests": test_results},
        )

    def _format_code_with_black_if_available(self, code: str) -> str:
        black_path = shutil.which("black")
        if not black_path:
            return code
        with tempfile.NamedTemporaryFile("w+", suffix=".py", delete=False) as tf:
            tf.write(code)
            tf.flush()
            tf_name = tf.name
        try:
            subprocess.run([black_path, tf_name, "--fast"], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
            with open(tf_name, "r", encoding="utf-8") as f:
                return f.read()
        finally:
            try:
                os.unlink(tf_name)
            except Exception:
                pass

    def _run_tests_in_sandbox_if_possible(self, code: str) -> Dict[str, Any]:
        if "if __name__" not in code and "pytest" not in code and "unittest" not in code:
            return {"ran": False, "reason": "no_tests_detected"}

        tmpdir = Path(tempfile.mkdtemp(prefix="2ndbrain_test_"))
        try:
            source_file = tmpdir / "candidate.py"
            source_file.write_text(code, encoding="utf-8")
            pytest = shutil.which("pytest")
            if pytest:
                cmd = [pytest, "-q", str(source_file)]
            else:
                cmd = [shutil.which("python") or "python", "-m", "unittest", "discover", "-v"]
            try:
                proc = subprocess.run(cmd, cwd=str(tmpdir), capture_output=True, text=True, timeout=30)
                ok = proc.returncode == 0
                return {"ran": True, "ok": ok, "stdout": proc.stdout, "stderr": proc.stderr, "cmd": cmd}
            except subprocess.TimeoutExpired:
                return {"ran": True, "ok": False, "stdout": "", "stderr": "timeout", "cmd": cmd}
            except Exception as exc:
                return {"ran": True, "ok": False, "stdout": "", "stderr": repr(exc), "cmd": cmd}
        finally:
            try:
                shutil.rmtree(tmpdir)
            except Exception:
                pass

    def human_approve_and_deploy(self, target_file_path: str, allow_override: bool = False) -> WorkflowResult:
        try:
            resolved = self._validate_target_path(target_file_path)
        except Exception as exc:
            return WorkflowResult(success=False, target_file_path=target_file_path, error=f"path_validation:{exc}")

        staging = resolved.with_suffix(resolved.suffix + ".staging")
        if not staging.exists():
            return WorkflowResult(success=False, target_file_path=str(resolved), error="no_staging_artifact_found")

        code = staging.read_text(encoding="utf-8")
        ok, warnings = self._validate_and_sanitize_code(code)
        if not ok and not allow_override:
            return WorkflowResult(success=False, target_file_path=str(resolved), error="artifact_blocked_by_validation", warnings=warnings)

        validate = getattr(self.persistence, "validate_deploy", None)
        if callable(validate):
            valid, msg = validate(str(resolved), code)
            if not valid and not allow_override:
                return WorkflowResult(success=False, target_file_path=str(resolved), error="persistence_rejected:" + str(msg))

        try:
            if hasattr(self.persistence, "native_deploy_code"):
                msg = self.persistence.native_deploy_code(str(resolved), code)
            else:
                resolved.parent.mkdir(parents=True, exist_ok=True)
                staging.replace(resolved)
                msg = f"wrote_file:{resolved}"
            try:
                if hasattr(self.persistence, "append_log"):
                    self.persistence.append_log(json.dumps({"action": "human_deploy", "target": str(resolved)}))
            except Exception:
                logger.warning("failed to append WAL (non-fatal)")

            return WorkflowResult(success=True, target_file_path=str(resolved), deploy_message=str(msg), warnings=warnings)
        except Exception as exc:
            return WorkflowResult(success=False, target_file_path=str(resolved), error=f"deploy_failed:{exc}", warnings=warnings)
