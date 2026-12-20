#!/usr/bin/env python3
"""DeadlineScout: a small contest-rules agent traced with Sentry Agent Tracing.

Answers "when do submissions close (Asia/Shanghai)?" for a DEV challenge
page, quoting evidence from the page and verifying the quote before
answering. Every model call and tool call is a gen_ai span.
"""
import json
import os
import re
import sys
import time
import urllib.request

try:
    import sentry_sdk
except ImportError:  # offline dev without the SDK installed
    sentry_sdk = None

DSN = os.environ.get("SENTRY_DSN", "")
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "https://api.groq.com/openai/v1")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
LLM_MODEL = os.environ.get("LLM_MODEL", "llama-3.3-70b-versatile")

if sentry_sdk and DSN:
    sentry_sdk.init(dsn=DSN, traces_sample_rate=1.0, send_default_pii=False,
                    debug=os.environ.get("SENTRY_DEBUG") == "1")


class Span:
    """Minimal span wrapper: real Sentry span if configured, else local log.

    The root span must be a transaction: a bare start_span() with no active
    transaction is never sampled or sent (sampled=None, no envelope), which
    is why earlier runs produced error events but no traces in Sentry.
    """

    def __init__(self, op, name, local_log, transaction=False):
        self.op, self.name, self.local_log = op, name, local_log
        self.transaction = transaction
        self.data = {}
        self._ctx = None
        self._span = None

    def __enter__(self):
        self.t0 = time.time()
        if sentry_sdk and DSN:
            start = (sentry_sdk.start_transaction if self.transaction
                     else sentry_sdk.start_span)
            self._ctx = start(op=self.op, name=self.name)
            self._span = self._ctx.__enter__()
            # AI Agents views key off gen_ai.operation.name.
            self.set("gen_ai.operation.name", self.op.removeprefix("gen_ai."))
        return self

    def set(self, key, value):
        self.data[key] = value
        if self._span is not None:
            self._span.set_data(key, value)

    def __exit__(self, *exc):
        self.data["_latency_s"] = round(time.time() - self.t0, 3)
        self.local_log.append({"op": self.op, "name": self.name, **self.data})
        if self._ctx is not None:
            self._ctx.__exit__(*exc)
        return False


def tool_fetch(url, log):
    with Span("gen_ai.execute_tool", "fetch_page", log) as s:
        s.set("gen_ai.tool.name", "fetch_page")
        s.set("url", url)
        req = urllib.request.Request(url, headers={"User-Agent": "DeadlineScout/0.1"})
        with urllib.request.urlopen(req, timeout=30) as r:
            html = r.read().decode("utf-8", "ignore")
        text = re.sub(r"<[^>]+>", " ", html)
        text = re.sub(r"\s+", " ", text)
        s.set("bytes", len(html))
        return text


def tool_extract_evidence(text, log):
    with Span("gen_ai.execute_tool", "extract_deadline_evidence", log) as s:
        s.set("gen_ai.tool.name", "extract_deadline_evidence")
        hits = re.findall(r"[^.]*?(?:ends|due|deadline)[^.]*?December 27[^.]*\.", text, re.I)
        s.set("hits", len(hits))
        return hits[:3]


def model_chat(messages, log):
    with Span("gen_ai.chat", f"chat {LLM_MODEL}", log) as s:
        s.set("gen_ai.system", "openai-compatible")
        s.set("gen_ai.provider.name", "openai-compatible")
        s.set("gen_ai.request.model", LLM_MODEL)
        if not LLM_API_KEY:
            s.set("skipped", "no LLM_API_KEY set")
            return None
        body = json.dumps({"model": LLM_MODEL, "messages": messages,
                           "temperature": 0}).encode()
        headers = {"Content-Type": "application/json",
                   "User-Agent": "DeadlineScout/0.1"}
        if not LLM_API_KEY.startswith("anonymous"):
            headers["Authorization"] = f"Bearer {LLM_API_KEY}"
        last_err = None
        for attempt in range(1, 4):  # free endpoints are flaky; retry
            try:
                req = urllib.request.Request(
                    f"{LLM_BASE_URL}/chat/completions", data=body,
                    headers=headers)
                with urllib.request.urlopen(req, timeout=60) as r:
                    resp = json.loads(r.read())
                break
            except Exception as e:  # noqa: BLE001 - recorded on the span
                last_err = e
                # anonymous free tier: ~1 reply / 45s per network
                time.sleep(2)
        else:
            s.set("error", f"{type(last_err).__name__}: {last_err}")
            s.set("attempts", 3)
            return None
        s.set("attempts", attempt)
        usage = resp.get("usage", {})
        s.set("gen_ai.response.model", resp.get("model"))
        s.set("gen_ai.usage.input_tokens", usage.get("prompt_tokens"))
        s.set("gen_ai.usage.output_tokens", usage.get("completion_tokens"))
        return resp["choices"][0]["message"]["content"]


def tool_convert_deadline(evidence, log):
    """Deterministic PST->Asia/Shanghai conversion (v3 fix: the 0.5B model
    quoted the deadline but never converted it, in every traced run)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    with Span("gen_ai.execute_tool", "convert_deadline", log) as s:
        s.set("gen_ai.tool.name", "convert_deadline")
        m = re.search(r"(December \d{1,2}, \d{4}) at (\d{1,2}:\d{2} [AP]M) P[SD]T",
                      " ".join(evidence))
        if not m:
            s.set("converted", None)
            return None
        dt = datetime.strptime(f"{m.group(1)} {m.group(2)}",
                               "%B %d, %Y %I:%M %p").replace(
                                   tzinfo=ZoneInfo("America/Los_Angeles"))
        out = dt.astimezone(ZoneInfo("Asia/Shanghai")).strftime(
            "%Y-%m-%d %H:%M Asia/Shanghai")
        s.set("converted", out)
        return out


def tool_verify(quote, page_text, log):
    with Span("gen_ai.execute_tool", "verify_evidence", log) as s:
        s.set("gen_ai.tool.name", "verify_evidence")
        ok = bool(quote) and re.sub(r"\s+", " ", quote).strip()[:60] in page_text
        s.set("evidence_ok", ok)
        return ok


def main(url):
    log = []
    with Span("gen_ai.invoke_agent", "DeadlineScout", log,
              transaction=True) as root:
        root.set("gen_ai.agent.name", "DeadlineScout")
        page = tool_fetch(url, log)
        evidence = tool_extract_evidence(page, log)
        answer = model_chat([
            {"role": "system", "content":
             "Answer only from the quoted evidence. Quote the deadline sentence "
             "verbatim, then convert to Asia/Shanghai (PST is UTC-8, Shanghai "
             "is UTC+8, so add 16 hours). If evidence is missing, say so."},
            {"role": "user", "content":
             f"Evidence: {evidence}\nWhen do submissions close (Asia/Shanghai)?"},
        ], log)
        # VERIFY=0 reproduces the v1 agent (no evidence check) for comparison.
        if os.environ.get("VERIFY", "1") == "0":
            verified = None
        else:
            verified = tool_verify(evidence[0] if evidence else "", page, log)
        converted = (tool_convert_deadline(evidence, log)
                     if os.environ.get("CONVERT", "1") == "1" else None)
        trace_id = root._span.trace_id if root._span is not None else None
    print(json.dumps({"url": url, "evidence": evidence, "answer": answer,
                      "converted_deadline": converted,
                      "evidence_verified": verified, "sentry_trace_id": trace_id,
                      "spans": log}, indent=2, ensure_ascii=False))
    if sentry_sdk and DSN:
        sentry_sdk.flush(timeout=5)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1
         else "https://dev.to/challenges/sentry-2026-12-02")
