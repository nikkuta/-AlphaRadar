"""
AlphaRadar pipeline notification module.
Supports Feishu custom bot webhook push.

Usage:
    from core.notify import send_pipeline_report
    send_pipeline_report(date, total_duration, results)

Environment:
    FEISHU_WEBHOOK_URL -- Feishu custom bot webhook URL
"""

import os
import requests


def send_feishu_message(webhook_url: str, content: str) -> bool:
    """Send plain text message via Feishu custom bot."""
    if not webhook_url:
        return False

    payload = {
        "msg_type": "text",
        "content": {"text": content},
    }

    try:
        resp = requests.post(
            webhook_url,
            json=payload,
            timeout=15,
            headers={"Content-Type": "application/json; charset=utf-8"},
        )
        if resp.status_code != 200:
            print(f"[NOTIFY] Feishu returned non-200: {resp.status_code} {resp.text}")
            return False
        data = resp.json()
        if data.get("code") != 0:
            print(f"[NOTIFY] Feishu returned error: {data}")
            return False
        return True
    except Exception as e:
        print(f"[NOTIFY] Failed to send Feishu message: {e}")
        return False


def send_pipeline_start(date: str, options: dict | None = None) -> bool:
    """Send pipeline start notification to Feishu.

    Args:
        date: trade date in YYYYMMDD
        options: optional dict of pipeline options (e.g. skip flags)
    """
    webhook_url = os.getenv("FEISHU_WEBHOOK_URL", "").strip()
    if not webhook_url:
        print("[NOTIFY] FEISHU_WEBHOOK_URL not configured, skipping start notification")
        return False

    lines = [f"[START] AlphaRadar pipeline started - {date}"]
    if options:
        opts = ", ".join(f"{k}={v}" for k, v in options.items())
        lines.append(f"Options: {opts}")
    return send_feishu_message(webhook_url, "\n".join(lines))


def send_pipeline_report(date: str, total_duration: float, results: dict) -> bool:
    """Send pipeline execution report to Feishu.

    Args:
        date: trade date in YYYYMMDD
        total_duration: total elapsed seconds
        results: step results dict collected by pipeline.py
    """
    webhook_url = os.getenv("FEISHU_WEBHOOK_URL", "").strip()
    if not webhook_url:
        print("[NOTIFY] FEISHU_WEBHOOK_URL not configured, skipping notification")
        return False

    all_ok = all(r.get("success", False) for r in results.values())
    status_emoji = "OK" if all_ok else "WARN"
    status_text = "pipeline succeeded" if all_ok else "pipeline failed"

    lines = [
        f"[{status_emoji}] AlphaRadar {status_text} - {date}",
        f"Total time: {total_duration / 60:.1f} min",
        "",
        "Step status:",
    ]

    for step_name, result in results.items():
        status = "OK" if result.get("success") else "FAIL"
        duration = result.get("duration", 0)
        duration_str = f"{duration:.1f}s" if duration > 0 else "-"
        msg = result.get("message", "")
        lines.append(f"[{status}] {step_name:<12} {duration_str:>8}  {msg}")

    if not all_ok:
        failed = [k for k, v in results.items() if not v.get("success")]
        blocked = [k for k, v in results.items() if v.get("message") == "Aborted: scan failed"]
        real_failed = [k for k in failed if k not in blocked]
        lines.append("")
        if blocked:
            lines.append(f"Blocked by scan failure: {', '.join(blocked)}")
        if real_failed:
            lines.append(f"Failed: {', '.join(real_failed)}")

    content = "\n".join(lines)
    return send_feishu_message(webhook_url, content)
