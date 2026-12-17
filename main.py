"""Combined entrypoint for the Nodaroo python-server.

Runs FIVE services on one stdlib HTTP server, on
0.0.0.0:$PORT (panel assigns the port via SERVER_PORT, mapped to
PORT by setport.pth):

  MingLi Agent (muxiawei-ai/mingli-bench):
    GET  /           MingLi web UI
    GET  /health     status, model
    POST /chart      Bazi chart
    POST /agent      chart + Gemini interpretation

  bazi-skill (jinchenma94/bazi-skill, Claude Skill, stdlib only):
    GET  /bazi       Bazi chart form page
    POST /bazi       chart only (pillars, dayun, liunian, shensha)
    POST /bazi/agent chart + Gemini interpretation

  human-writing (KKKKhazix/human-writing 1.2.0, Claude Code Skill):
    GET  /write      Writing form page
    POST /write      write new piece (topic + materials + length + type)
    POST /write/rewrite  rewrite a draft (去AI味 / 改稿)
    POST /write/check     run scripts/check_prose.py on a text

  masters (alchaincyf/nuwa-skill 2.0.2, 女娲 · Skill造人术):
    GET  /masters        Masters test page (list + chat + distill)
    GET  /masters/list   16 built-in masters + any custom ones
    GET  /masters/<id>   full compact profile for one master
    POST /masters/chat   chat with a master (built-in id or custom profile)
    POST /masters/distill  distill a NEW master (simplified, one LLM call)
    GET  /masters/tts/voices  Edge TTS voice allowlist (6 Mandarin voices)
    POST /masters/tts    speak a reply with free Microsoft Edge TTS
                         (no key; synthesis must be verified live on the
                         server — it is blocked on the dev VM by the
                         egress proxy, see masters_tts.py)

  stock (ZhuLinsen/daily_stock_analysis, lightweight wrapper):
    GET  /stock       stock form page
    GET  /stock/list  Zheng's watchlist (301251/301682/301319/002962)
    POST /stock/analyze      quote + local indicators + Gemini read
    POST /stock/market-review  indices + breadth + Gemini review

No-LLM mode by default: /agent returns the local chart/report only.
To enable LLM interpretation, set in the server-root .env:
  MODEL=gemini-3.5-flash-lite   (NO "google/" prefix: that routes
                                 to OpenRouter instead of native Google)
  GOOGLE_API_KEY=<key>
and restart. The .env file is loaded here (with a manual fallback
when python-dotenv is absent) before MODEL is read.

Optional free backup (added 2026-12-17): set GROQ_API_KEY (and
optionally GROQ_MODEL, default openai/gpt-oss-120b) and any primary
failure (429/5xx/timeout/auth/empty) retries once on Groq's free
tier. Without GROQ_API_KEY nothing changes. See fallback_client.py.

History: mingli-bench deployed 2026-11-29, live at
http://se5.nodaroo.fun:26031, /health model gemini-3.5-flash-lite,
POST /agent verified working. bazi-skill added 2026-11-30.
human-writing added 2026-12-03 (local build only, not yet uploaded).
masters added 2026-12-04 (local build only, not yet uploaded).
feng-ge (16th built-in master) added 2026-12-04, live the same day.
Edge TTS /masters/tts added 2026-12-04 (local build only, not yet
uploaded; live server test required — see masters_tts.py).
stock (lightweight daily_stock_analysis wrapper) added 2026-12-06
(local build only, not yet uploaded).
"""
import os
import sys
from http.server import ThreadingHTTPServer
from urllib.parse import urlparse

_HERE = os.path.dirname(os.path.abspath(__file__))


def _load_env_file(path):
    try:
        from dotenv import load_dotenv
    except ImportError:
        load_dotenv = None
    if load_dotenv is not None:
        load_dotenv(path)
        return
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = value
    except FileNotFoundError:
        pass


_load_env_file(os.path.join(_HERE, ".env"))

sys.path.insert(0, os.path.join(_HERE, "mingli-bench"))
sys.path.insert(0, _HERE)

import bazi_api  # noqa: E402
import fallback_client  # noqa: E402
import masters_api  # noqa: E402
import masters_tts  # noqa: E402
import stock_api  # noqa: E402
import write_api  # noqa: E402
from mingli_bench.api import (  # noqa: E402
    ApiConfig,
    MingLiApiHandler,
    create_model_client,
)


class CombinedHandler(MingLiApiHandler):
    """MingLi handler plus /bazi* routes (bazi-skill), /write* routes
    (human-writing) and /masters* routes (nuwa-skill)."""

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/stock":
            self._send_html(200, stock_api.STOCK_HTML)
            return
        if path == "/stock/list":
            self._send_json(200, stock_api.list_watchlist())
            return
        if path == "/bazi":
            self._send_html(200, bazi_api.BAZI_HTML)
            return
        if path == "/write":
            self._send_html(200, write_api.WRITE_HTML)
            return
        if path == "/masters":
            self._send_html(200, masters_api.MASTERS_HTML)
            return
        if path == "/masters/list":
            self._send_json(200, masters_api.list_masters())
            return
        if path == "/masters/tts/voices":
            self._send_json(200, masters_tts.list_voices())
            return
        if path.startswith("/masters/"):
            master_id = path[len("/masters/"):].strip("/")
            if master_id and "/" not in master_id:
                profile = masters_api.get_master(master_id)
                if profile is None:
                    self._send_json(404, {"error": {
                        "type": "NotFound",
                        "message": "没有这个大师：%s" % master_id,
                    }})
                else:
                    self._send_json(200, profile)
                return
        if path == "/health":
            health = {
                "status": "ok",
                "service": "mingli-bench + bazi-skill + human-writing + masters + stock",
                "endpoints": ["/", "/health", "/chart", "/agent",
                              "/bazi", "/bazi/agent",
                              "/write", "/write/rewrite", "/write/check",
                              "/masters", "/masters/list",
                              "/masters/chat", "/masters/distill",
                              "/masters/tts", "/masters/tts/voices",
                              "/stock", "/stock/list",
                              "/stock/analyze", "/stock/market-review"],
                "model": self._model_name(),
            }
            groq = getattr(self._model_client(), "groq", None)
            if groq is not None:
                health["fallback_model"] = "groq/" + groq.model_name
            self._send_json(200, health)
            return
        super().do_GET()

    def _send_json(self, status, payload):
        super()._send_json(status, payload)
        try:
            self.wfile.flush()
        except Exception:
            pass

    def _send_audio(self, status, audio, voice):
        self.send_response(status)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Content-Length", str(len(audio)))
        self.send_header("X-TTS-Voice", voice)
        self.end_headers()
        if audio:
            self.wfile.write(audio)
        try:
            self.wfile.flush()
        except Exception:
            pass

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/stock/analyze":
            try:
                payload = self._read_json_body()
                code = payload.get("code") if isinstance(payload, dict) else None
                if not code:
                    raise ValueError("code 不能为空，如 600519、301251")
                result = stock_api.analyze_stock(str(code), self._model_client())
                self._send_json(200, result)
                return
            except ValueError as error:
                self._send_json(400, {"error": {
                    "type": "ValueError", "message": str(error)}})
                return
            except Exception as error:
                # Quote / K-line upstream failure: 502, plain message,
                # no traceback and never any secret.
                self._send_json(502, {"error": {
                    "type": error.__class__.__name__,
                    "message": str(error) or "行情获取失败，请稍后再试",
                }})
                return
        if path == "/stock/market-review":
            try:
                result = stock_api.market_review(self._model_client())
                self._send_json(200, result)
                return
            except Exception as error:
                self._send_json(502, {"error": {
                    "type": error.__class__.__name__,
                    "message": str(error) or "大盘复盘失败，请稍后再试",
                }})
                return
        if path in ("/bazi", "/bazi/agent"):
            try:
                payload = self._read_json_body()
                chart = bazi_api.bazi_chart(payload)
                # "report" is the full pai_pan markdown text, needed only
                # for the LLM prompt; it duplicates the chart data and
                # bloats the response, so it never goes over the wire.
                report = chart.pop("report", "")
                if path == "/bazi":
                    self._send_json(200, chart)
                    return
                question = payload.get("question")
                background = payload.get("background")
                result = dict(chart)
                result["interpretation"] = bazi_api.bazi_interpret(
                    dict(chart, report=report), question, self._model_client(),
                    background=background,
                )
                self._send_json(200, result)
                return
            except Exception as error:
                self._send_json(400, {
                    "error": {
                        "type": error.__class__.__name__,
                        "message": str(error),
                    }
                })
                return
        if path in ("/write", "/write/rewrite", "/write/check"):
            try:
                payload = self._read_json_body()
                if path == "/write":
                    result = write_api.write_new(payload, self._model_client())
                elif path == "/write/rewrite":
                    result = write_api.rewrite(payload, self._model_client())
                else:
                    text = payload.get("text") if isinstance(payload, dict) else None
                    result = write_api.check_text(text)
                self._send_json(200, result)
                return
            except Exception as error:
                self._send_json(400, {
                    "error": {
                        "type": error.__class__.__name__,
                        "message": str(error),
                    }
                })
                return
        if path == "/masters/tts":
            try:
                payload = self._read_json_body()
                audio, voice = masters_tts.synthesize(payload)
                self._send_audio(200, audio, voice)
                return
            except ValueError as error:
                self._send_json(400, {"error": {
                    "type": "ValueError", "message": str(error)}})
                return
            except Exception as error:
                # Edge TTS / upstream failure: 502, plain message, no
                # traceback and never any secret.
                self._send_json(502, {"error": {
                    "type": error.__class__.__name__,
                    "message": str(error) or "配音失败，请稍后再试",
                }})
                return
        if path in ("/masters/chat", "/masters/distill"):
            try:
                payload = self._read_json_body()
                if path == "/masters/chat":
                    result = masters_api.chat(payload, self._model_client())
                else:
                    result = masters_api.distill(payload, self._model_client())
                self._send_json(200, result)
                return
            except LookupError as error:
                self._send_json(404, {"error": {
                    "type": "NotFound", "message": str(error)}})
                return
            except ValueError as error:
                self._send_json(400, {"error": {
                    "type": "ValueError", "message": str(error)}})
                return
            except Exception as error:
                # LLM / upstream failure: 502, plain message, no traceback
                # and never any secret.
                self._send_json(502, {"error": {
                    "type": error.__class__.__name__,
                    "message": str(error) or "模型调用失败，请稍后再试",
                }})
                return
        super().do_POST()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8765"))
    model = os.environ.get("MODEL") or None
    print(f"Starting MingLi Agent + bazi-skill + human-writing + masters + stock on 0.0.0.0:{port} model={model}", flush=True)
    try:
        model_client = create_model_client(model) if model else None
    except Exception as error:
        # No key (or bad key) must not kill the whole server: run in
        # no-LLM mode (charts/quotes/indicators only) until a valid
        # GOOGLE_API_KEY is set and the service restarts.
        print(f"WARNING: model client unavailable ({error}); running in no-LLM mode.", flush=True)
        model_client = None
    # Optional Groq free-tier backup: only active when GROQ_API_KEY is
    # set; primary success path is untouched (see fallback_client.py).
    model_client = fallback_client.maybe_wrap_with_groq_fallback(model_client)
    server = ThreadingHTTPServer(("0.0.0.0", port), CombinedHandler)
    server.api_config = ApiConfig(model_name=model)
    server.model_client = model_client
    print(f"MingLi API server running at http://0.0.0.0:{port}", flush=True)
    print("Open the web UI or use: GET /health, POST /chart, POST /agent, POST /bazi, POST /bazi/agent, POST /write, POST /write/rewrite, POST /write/check, GET /masters, GET /masters/list, POST /masters/chat, POST /masters/distill, POST /masters/tts, GET /masters/tts/voices", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.", flush=True)
    finally:
        server.shutdown()
        server.server_close()
