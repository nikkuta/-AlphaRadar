"""
AlphaRadar pipeline notification module.
Supports Feishu custom bot webhook push (text + interactive card).

Usage:
    from core.notify import send_pipeline_report, send_daily_report
    send_pipeline_report(date, total_duration, results)
    send_daily_report(date, report_data)

Environment:
    FEISHU_WEBHOOK_URL -- Feishu custom bot webhook URL
"""

import os
import time
import requests


def send_feishu_message(webhook_url: str, content: str) -> bool:
    """Send plain text message via Feishu custom bot."""
    if not webhook_url:
        return False

    # 飞书卡片 lark_md 长度安全截断，防止超限返回 400 丢弃整张卡片
    max_len = 8000
    if len(content) > max_len:
        content = content[:max_len] + "\n\n...（内容过长已截断，详见本地 Web 复盘页面）"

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
        if data.get("code", data.get("StatusCode")) != 0:
            print(f"[NOTIFY] Feishu returned error: {data}")
            return False
        return True
    except Exception as e:
        print(f"[NOTIFY] Failed to send Feishu message: {e}")
        return False


def send_feishu_card(webhook_url: str, title: str, content: str, template: str = "blue") -> bool:
    """Send interactive card message via Feishu custom bot.

    Args:
        webhook_url: Feishu custom bot webhook URL
        title: card header title
        content: markdown content in card body
        template: card header color template (blue/green/red/orange/purple/grey)
    """
    if not webhook_url:
        return False

    # 飞书卡片 lark_md 长度安全截断，防止超限返回 400 丢弃整张卡片
    max_len = 8000
    if len(content) > max_len:
        content = content[:max_len] + "\n\n...（内容过长已截断，详见本地 Web 复盘页面）"

    payload = {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {"tag": "plain_text", "content": title},
                "template": template,
            },
            "elements": [
                {
                    "tag": "div",
                    "text": {"tag": "lark_md", "content": content},
                }
            ],
        },
    }

    try:
        resp = requests.post(
            webhook_url,
            json=payload,
            timeout=15,
            headers={"Content-Type": "application/json; charset=utf-8"},
        )
        if resp.status_code != 200:
            print(f"[NOTIFY] Feishu card returned non-200: {resp.status_code} {resp.text}")
            return False
        data = resp.json()
        if data.get("code", data.get("StatusCode")) != 0:
            print(f"[NOTIFY] Feishu card returned error: {data}")
            return False
        return True
    except Exception as e:
        print(f"[NOTIFY] Failed to send Feishu card: {e}")
        return False


def send_daily_report(date: str, report_data: dict) -> bool:
    """Send daily review report as 4 Feishu card messages.

    Args:
        date: trade date in YYYYMMDD
        report_data: dict with keys:
            - market: markdown string for market overview
            - theme: markdown string for theme radar
            - signals: markdown string for stock signals
            - xueqiu: markdown string for big-V summaries

    Returns:
        True if all 4 messages sent successfully, False otherwise.
    """
    webhook_url = os.getenv("FEISHU_WEBHOOK_URL", "").strip()
    if not webhook_url:
        try:
            from dotenv import load_dotenv
            from pathlib import Path
            load_dotenv(Path(__file__).resolve().parent.parent.parent / "config" / ".env")
            webhook_url = os.getenv("FEISHU_WEBHOOK_URL", "").strip()
        except Exception:
            pass
    if not webhook_url:
        print("[NOTIFY] FEISHU_WEBHOOK_URL not configured, skipping daily report")
        return False

    sections = [
        ("market",   f"[AlphaRadar] {date} 大盘",  "blue"),
        ("theme",    f"[AlphaRadar] {date} 主线",  "purple"),
        ("signals",  f"[AlphaRadar] {date} 选股",  "green"),
        ("xueqiu",   f"[AlphaRadar] {date} 大V动态", "orange"),
    ]

    non_empty = [
        (key, title, template, report_data.get(key, "").strip())
        for key, title, template in sections
    ]
    all_ok = True
    for idx, (key, title, template, content) in enumerate(non_empty):
        if not content:
            print(f"[NOTIFY] {key} section empty, skipping")
            continue

        ok = send_feishu_card(webhook_url, title, content, template)
        if not ok:
            print(f"[NOTIFY] Failed to send {key} section")
            all_ok = False
        if idx < len(non_empty) - 1:
            time.sleep(1.5)  # 避免触发飞书频率限制

    return all_ok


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
