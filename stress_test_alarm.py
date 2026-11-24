#!/usr/bin/env python3
"""压测脚本:同一个 query 调玩偶 N 次,每次 new session,统计回复分布。

用法:
  # 服务器上跑(必须 source .env + 有 AIVS SDK)
  python3 stress_test_alarm.py --query "设置一分钟后的闹钟" --n 100 --env pv

  # 结果落地 stress_test_alarm_<timestamp>.xlsx
"""
import argparse
import os
import sys
import time
import re
import threading
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

import pipi_api


def is_unsupported(reply: str) -> bool:
    """判断回复是否表达「我不支持」语义（中文 + 英文双语）。

    中文关键词:不能 / 不会 / 无法 / 不支持 / 暂时不 / 帮不了 / 还没 / 做不到 / 还不能 / 不懂
    英文关键词:can't / cannot / won't / not supported / unable to / no way / out of scope
    """
    if not reply:
        return False
    text = reply.lower()
    keywords = [
        # 中文
        "不能", "不会", "无法", "不支持", "暂时不", "帮不了",
        "还没", "做不到", "还不能", "不懂", "没办法", "不擅长",
        "设不了", "调不了", "定不了", "开不了", "关不了",
        "我不", "没有这", "没这个",
        # 英文
        "can't", "cannot", "won't", "not supported", "unable to",
        "no way", "can't do that", "not able to", "i don't support",
        "i can't help", "not available", "doesn't support",
        "isn't supported", "not gonna", "out of scope", "i can not",
    ]
    return any(kw in text for kw in keywords)


def worker(idx, query, device_id, user_id, aivs_env):
    """单次调用,返回 dict。"""
    pipi_api.set_aivs_env(aivs_env)
    messages = [{"role": "user", "content": query}]
    t0 = time.time()
    try:
        result = pipi_api.call_aivs_stream(
            messages,
            device_id=device_id,
            user_id=user_id,
            is_new_session=True,
            timeout=90,
        )
    except Exception as e:
        return {
            "idx": idx,
            "ok": False,
            "reply": "",
            "error": str(e),
            "elapsed_ms": int((time.time() - t0) * 1000),
        }
    elapsed = int((time.time() - t0) * 1000)
    reply = result.get("full_text", "") or ""
    err = result.get("error") or ""
    return {
        "idx": idx,
        "ok": not err,
        "reply": reply,
        "error": err,
        "elapsed_ms": elapsed,
        "response_time_ms": result.get("response_time_ms", -1),
        "ttfb_ms": result.get("ttfb_ms", -1),
    }


def write_excel(rows, out_path, query, aivs_env, n):
    headers = [
        "idx", "success", "reply", "reply_len",
        "is_unsupported_kw", "elapsed_ms", "response_time_ms", "ttfb_ms",
        "error",
    ]
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "stress_test"
    ws.append(headers)
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
    thin = Border(left=Side(style="thin"), right=Side(style="thin"),
                  top=Side(style="thin"), bottom=Side(style="thin"))
    for col_idx in range(1, len(headers) + 1):
        c = ws.cell(row=1, column=col_idx)
        c.font = header_font
        c.fill = header_fill
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = thin
    ws.freeze_panes = "A2"

    for r in rows:
        ws.append([
            r["idx"],
            "yes" if r["ok"] else "no",
            r["reply"],
            len(r["reply"]),
            "yes" if is_unsupported(r["reply"]) else "no",
            r["elapsed_ms"],
            r.get("response_time_ms", -1),
            r.get("ttfb_ms", -1),
            r.get("error", ""),
        ])
        for col_idx in range(1, len(headers) + 1):
            ws.cell(row=ws.max_row, column=col_idx).alignment = Alignment(
                vertical="top", wrap_text=True
            )

    widths = {"idx": 6, "success": 8, "reply": 80, "reply_len": 10,
              "is_unsupported_kw": 16, "elapsed_ms": 12, "response_time_ms": 16,
              "ttfb_ms": 12, "error": 40}
    for col_idx, h in enumerate(headers, 1):
        ws.column_dimensions[ws.cell(row=1, column=col_idx).column_letter].width = widths.get(h, 15)

    # 概要 sheet
    ws2 = wb.create_sheet("summary")
    success = sum(1 for r in rows if r["ok"])
    fail = n - success
    unsupported = sum(1 for r in rows if r["ok"] and is_unsupported(r["reply"]))
    supported_keyword = sum(1 for r in rows if r["ok"] and not is_unsupported(r["reply"]))
    avg_ms = sum(r["elapsed_ms"] for r in rows) / max(n, 1)
    p50 = sorted([r["elapsed_ms"] for r in rows])[n // 2] if n else 0
    p99 = sorted([r["elapsed_ms"] for r in rows])[min(n - 1, int(n * 0.99))] if n else 0

    summary_rows = [
        ["query", query],
        ["aivs_env", aivs_env],
        ["target_device_id", os.environ.get("AIVS_FIXED_DID", "998148987")],
        ["total", n],
        ["success", success],
        ["failed", fail],
        ["unsupported_keyword_hit", unsupported],
        ["unsupported_rate", f"{unsupported}/{n} = {unsupported/n*100:.1f}%" if n else "0"],
        ["supported_keyword_miss", supported_keyword],
        ["supported_rate", f"{supported_keyword}/{n} = {supported_keyword/n*100:.1f}%" if n else "0"],
        ["avg_elapsed_ms", int(avg_ms)],
        ["p50_elapsed_ms", p50],
        ["p99_elapsed_ms", p99],
        ["generated_at", datetime.now().strftime("%Y-%m-%d %H:%M:%S")],
    ]
    ws2.append(["metric", "value"])
    for col_idx in range(1, 3):
        c = ws2.cell(row=1, column=col_idx)
        c.font = header_font
        c.fill = header_fill
    for row in summary_rows:
        ws2.append(row)
    ws2.column_dimensions["A"].width = 24
    ws2.column_dimensions["B"].width = 50

    wb.save(out_path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--query", default="设置一分钟后的闹钟")
    ap.add_argument("--n", type=int, default=100)
    ap.add_argument("--env", default="pv", help="AIVS env: pv / production / preview / staging / p4t")
    ap.add_argument("--device_id", default=os.environ.get("AIVS_FIXED_DID", "998148987"))
    ap.add_argument("--user_id", default="stress_test_alarm")
    ap.add_argument("--workers", type=int, default=1, help="并发数,AIVS demo 串行,默认 1")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    out_path = args.out or os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        f"stress_test_alarm_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx",
    )

    print(f"[STRESS] query={args.query!r} n={args.n} env={args.env} workers={args.workers}")
    print(f"[STRESS] device_id={args.device_id} user_id={args.user_id}")
    print(f"[STRESS] out={out_path}")

    rows = [None] * args.n
    done = [0]
    done_lock = threading.Lock()

    def run(idx):
        try:
            r = worker(idx, args.query, args.device_id, args.user_id, args.env)
        except Exception as e:
            r = {
                "idx": idx, "ok": False, "reply": "", "error": f"exception: {e}",
                "elapsed_ms": -1, "response_time_ms": -1, "ttfb_ms": -1,
            }
        with done_lock:
            done[0] += 1
            cur = done[0]
            ok = r["ok"]
            un = is_unsupported(r["reply"]) if ok else False
            print(f"[STRESS] {cur}/{args.n} idx={idx} ok={ok} unsupported_kw={un} elapsed={r['elapsed_ms']}ms err={r.get('error','')[:50]}", flush=True)
        return r

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=args.workers, thread_name_prefix="stress") as ex:
        futures = {ex.submit(run, i): i for i in range(args.n)}
        for fut in as_completed(futures):
            idx = futures[fut]
            rows[idx] = fut.result()
    total_elapsed = time.time() - t0
    print(f"\n[STRESS] total elapsed: {total_elapsed:.1f}s, avg {total_elapsed/args.n:.2f}s/req")

    write_excel(rows, out_path, args.query, args.env, args.n)
    success = sum(1 for r in rows if r["ok"])
    unsupported = sum(1 for r in rows if r["ok"] and is_unsupported(r["reply"]))
    print(f"\n[STRESS] result: success={success}/{args.n}, unsupported_keyword={unsupported}/{args.n}")
    print(f"[STRESS] excel: {out_path}")


if __name__ == "__main__":
    main()
