"""
串联调用 ParlantManager API：Step1 create-agent -> Step2 sop-confirm -> Step3 question-confirm。

用法（在项目根目录）:
  python -m parlantmanagerapi.run_full_pipeline

或:
  python parlantmanagerapi/run_full_pipeline.py

前置: 已启动服务
  python -m uvicorn parlantmanagerapi.app:app --host 127.0.0.1 --port 8007

输出: parlantmanagerapi/_step3_response.json（仅 Step3 响应 JSON，无额外说明头）
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

# 可通过环境变量覆盖，例如: set PARLANTMANAGER_API_BASE=http://127.0.0.1:8007
DEFAULT_BASE = "http://127.0.0.1:8007"
TIMEOUT_SEC = int(os.environ.get("PARLANTMANAGER_HTTP_TIMEOUT", "7200"))

# Step1 请求体（与 step1_api.md 示例一致；可自行改此字典）
STEP1_BODY = {
    "agentName": "msxf",
    "region": "中国",
    "industry": "金融",
    "industryDesc": "马上消费金融行业",
    "useCase": "客户贷款提示结清场景",
    "useCaseDesc": "客户贷款提示结清场景",
    "supportedLanguages": "zh-CN",
}

# Step3 里给每条澄清问题填的占位答案（可按业务改成真实答案）
ANSWER_PLACEHOLDER = (
    "按内部规则：以核心系统结清状态与触达记录为准；异常走重试与人工升级。"
    "流转以满足节点完成标准且无阻断项为前提。"
)


def post_json(base: str, path: str, payload: dict) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = Request(
        base.rstrip("/") + path,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=TIMEOUT_SEC) as resp:
            body = resp.read().decode("utf-8")
    except HTTPError as e:
        err = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code} {path}: {err}") from e
    except URLError as e:
        raise RuntimeError(f"连接失败 {path}: {e}") from e
    return json.loads(body)


def main() -> int:
    base = os.environ.get("PARLANTMANAGER_API_BASE", DEFAULT_BASE).strip()
    root = Path(__file__).resolve().parent.parent
    out_path = root / "parlantmanagerapi" / "_step3_response.json"

    print("Step1 POST /parlantmanager/create-agent ...", flush=True)
    r1 = post_json(base, "/parlantmanager/create-agent", STEP1_BODY)

    sop_parts = r1.get("sop") or []
    sop_str = "@".join(str(x).strip() for x in sop_parts)
    if sop_str:
        sop_str = sop_str + "@"

    step2 = {
        "taskId": r1["taskId"],
        "agentName": r1["agentName"],
        "region": r1.get("region", ""),
        "industry": r1["industry"],
        "industryDesc": r1["industryDesc"],
        "useCase": r1["useCase"],
        "useCaseDesc": r1["useCaseDesc"],
        "supportedLanguages": r1["supportedLanguages"],
        "sop": sop_str,
    }

    print("Step2 POST /parlantmanager/sop-confirm ...", flush=True)
    r2 = post_json(base, "/parlantmanager/sop-confirm", step2)

    questions = [
        {"question": item["question"], "answer": ANSWER_PLACEHOLDER}
        for item in (r2.get("questions") or [])
    ]

    step3 = {
        "taskId": r2["taskId"],
        "agentName": r2["agentName"],
        "region": r2.get("region", ""),
        "industry": r2["industry"],
        "industryDesc": r2["industryDesc"],
        "useCase": r2["useCase"],
        "useCaseDesc": r2["useCaseDesc"],
        "supportedLanguages": r2["supportedLanguages"],
        "sop": r2["sop"],
        "questions": questions,
        "persistArtifacts": False,
        "debugOutputDir": "",
    }

    print("Step3 POST /parlantmanager/question-confirm ... (耗时可数分钟到十余分钟)", flush=True)
    r3 = post_json(base, "/parlantmanager/question-confirm", step3)

    out_path.write_text(
        json.dumps(r3, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"OK -> {out_path}", flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as e:
        print(e, file=sys.stderr, flush=True)
        raise SystemExit(1)
