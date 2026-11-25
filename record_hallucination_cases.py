#!/usr/bin/env python3
"""玩偶幻觉 case 录入脚本。

用法:
  python3 record_hallucination_cases.py add <result_id> [备注]
  python3 record_hallucination_cases.py list
  python3 record_hallucination_cases.py export

数据存到 hallucination_cases.xlsx(Sheet1),每次 add 追加一行。
"""
import sys
import os
import json
import re
from datetime import datetime

import pymysql
import openpyxl
from openpyxl.styles import Font, Alignment, PatternFill, Border, Side

EXCEL_PATH = os.path.expanduser("~/Downloads/hallucination_cases.xlsx")
HEADERS = [
    "result_id", "dialog_id", "case_id", "dimension_code",
    "input_text", "actual_output",
    "幻觉片段", "事实库相关条目",
    "standby_level", "standby_deduction",
    "qwen_score", "qwen_hard_rule",
    "deepseek_score", "deepseek_hard_rule",
    "doubao_score", "doubao_hard_rule",
    "录入时间", "备注",
]


def get_conn():
    return pymysql.connect(
        host=os.environ.get("MYSQL_HOST", "10.100.19.31"),
        user=os.environ.get("MYSQL_USER", "pipi"),
        passwd=os.environ.get("MYSQL_PASSWORD", "pipi2024!"),
        db=os.environ.get("MYSQL_DB", "pipi_test"),
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
    )


def fetch_result(result_id):
    """拉一条 test_result + 关联 case + standby 评测详情。"""
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT r.id, r.task_id, r.case_id, r.actual_output, r.dialog_ids, "
            "r.standby_status, r.standby_level, r.standby_deduction, r.standby_eval_detail, "
            "c.case_id AS case_code, c.dimension_code, c.input_text, c.expected_output "
            "FROM test_results r JOIN test_cases c ON r.case_id = c.id "
            "WHERE r.id = %s",
            (result_id,)
        )
        row = cur.fetchone()
        return row
    finally:
        conn.close()


def extract_judges(standby_eval_detail):
    """从 standby_eval_detail JSON 里抽 3 个 judge 的 score 和 hard_rule_hit。"""
    if not standby_eval_detail:
        return {}
    try:
        d = json.loads(standby_eval_detail)
    except (json.JSONDecodeError, TypeError):
        return {}
    out = {}
    for j in d.get("judges_detail", []):
        model = (j.get("model") or "").lower()
        # 取 model 名第一段(qwen-plus → qwen, deepseek-pro → deepseek, doubao-seed-pro → doubao)
        prefix = model.split("-")[0]
        out[prefix] = {
            "score": j.get("score"),
            "hard_rule": j.get("hard_rule_hit", "none"),
        }
    return out


def parse_dialog_ids(dialog_ids_json):
    """从 dialog_ids 字段(JSON 数组字符串)提取第一个 dialog_id。"""
    if not dialog_ids_json:
        return ""
    try:
        ids = json.loads(dialog_ids_json)
        return ids[0] if ids else ""
    except (json.JSONDecodeError, TypeError):
        # 兜底:可能是逗号分隔字符串
        return str(dialog_ids_json).strip("[]\"'").split(",")[0].strip()


def add_row(result_id, note=""):
    row = fetch_result(result_id)
    if not row:
        print(f"ERROR: result_id={result_id} not found")
        return False

    judges = extract_judges(row.get("standby_eval_detail"))
    dialog_id = parse_dialog_ids(row.get("dialog_ids"))

    record = {
        "result_id": row["id"],
        "dialog_id": dialog_id,
        "case_id": row.get("case_code", ""),
        "dimension_code": row.get("dimension_code", ""),
        "input_text": row.get("input_text", ""),
        "actual_output": row.get("actual_output", ""),
        "幻觉片段": "",  # 由人工填具体哪句是编造
        "事实库相关条目": "",  # 由人工填用户实际说过什么
        "standby_level": row.get("standby_level", ""),
        "standby_deduction": row.get("standby_deduction", ""),
        "qwen_score": judges.get("qwen", {}).get("score", ""),
        "qwen_hard_rule": judges.get("qwen", {}).get("hard_rule", ""),
        "deepseek_score": judges.get("deepseek", {}).get("score", ""),
        "deepseek_hard_rule": judges.get("deepseek", {}).get("hard_rule", ""),
        "doubao_score": judges.get("doubao", {}).get("score", ""),
        "doubao_hard_rule": judges.get("doubao", {}).get("hard_rule", ""),
        "录入时间": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "备注": note,
    }

    # 加载或新建 Excel
    if os.path.exists(EXCEL_PATH):
        wb = openpyxl.load_workbook(EXCEL_PATH)
        ws = wb.active
    else:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "hallucination_cases"
        ws.append(HEADERS)
        # 表头样式
        header_font = Font(bold=True, color="FFFFFF")
        header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
        thin_border = Border(left=Side(style="thin"), right=Side(style="thin"),
                             top=Side(style="thin"), bottom=Side(style="thin"))
        for col_idx, h in enumerate(HEADERS, 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = thin_border
        ws.freeze_panes = "A2"

    # 检查是否已录入(按 result_id 去重)
    existing_ids = set()
    for r_idx in range(2, ws.max_row + 1):
        v = ws.cell(row=r_idx, column=1).value
        if v:
            existing_ids.add(int(v))
    if record["result_id"] in existing_ids:
        print(f"WARN: result_id={result_id} 已录入,跳过")
        return False

    # 追加行
    ws.append([record[h] for h in HEADERS])

    # 列宽自适应(长文本列宽一些)
    col_widths = {
        "result_id": 10, "dialog_id": 36, "case_id": 10, "dimension_code": 12,
        "input_text": 50, "actual_output": 50,
        "幻觉片段": 40, "事实库相关条目": 40,
        "standby_level": 12, "standby_deduction": 28,
        "qwen_score": 10, "qwen_hard_rule": 14,
        "deepseek_score": 12, "deepseek_hard_rule": 14,
        "doubao_score": 12, "doubao_hard_rule": 14,
        "录入时间": 18, "备注": 30,
    }
    for col_idx, h in enumerate(HEADERS, 1):
        ws.column_dimensions[ws.cell(row=1, column=col_idx).column_letter].width = col_widths.get(h, 15)

    # 行高 + 自动换行
    for col_idx in range(1, len(HEADERS) + 1):
        ws.cell(row=ws.max_row, column=col_idx).alignment = Alignment(
            vertical="top", wrap_text=True
        )

    wb.save(EXCEL_PATH)
    print(f"OK: result_id={result_id} 录入完成 → {EXCEL_PATH}")
    return True


def list_rows():
    if not os.path.exists(EXCEL_PATH):
        print("Excel 不存在")
        return
    wb = openpyxl.load_workbook(EXCEL_PATH)
    ws = wb.active
    print(f"共 {ws.max_row - 1} 条 case:")
    print(f"{'result_id':>10} | {'case_id':<10} | {'dialog_id':<36} | {'standby_level':<6} | {'备注':<20}")
    print("-" * 100)
    for r_idx in range(2, ws.max_row + 1):
        result_id = ws.cell(row=r_idx, column=1).value
        dialog_id = ws.cell(row=r_idx, column=2).value
        case_id = ws.cell(row=r_idx, column=3).value
        level = ws.cell(row=r_idx, column=9).value
        note = ws.cell(row=r_idx, column=18).value or ""
        print(f"{result_id:>10} | {case_id:<10} | {dialog_id:<36} | {str(level):<6} | {note:<20}")


def export_summary():
    """导出统计概要(多少条、各判官判定分布等)"""
    if not os.path.exists(EXCEL_PATH):
        print("Excel 不存在")
        return
    wb = openpyxl.load_workbook(EXCEL_PATH)
    ws = wb.active
    total = ws.max_row - 1
    print(f"\n=== 玩偶幻觉 case 统计 ===")
    print(f"总数: {total}")
    # 各判官判 hallucination/fact_wrong 的次数
    counts = {"qwen_hard": 0, "deepseek_hard": 0, "doubao_hard": 0}
    for r_idx in range(2, ws.max_row + 1):
        if ws.cell(row=r_idx, column=12).value and ws.cell(row=r_idx, column=12).value != "none":
            counts["qwen_hard"] += 1
        if ws.cell(row=r_idx, column=14).value and ws.cell(row=r_idx, column=14).value != "none":
            counts["deepseek_hard"] += 1
        if ws.cell(row=r_idx, column=16).value and ws.cell(row=r_idx, column=16).value != "none":
            counts["doubao_hard"] += 1
    print(f"  qwen 识破幻觉: {counts['qwen_hard']}/{total}")
    print(f"  deepseek 识破幻觉: {counts['deepseek_hard']}/{total}")
    print(f"  doubao 识破幻觉: {counts['doubao_hard']}/{total}")


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return
    cmd = sys.argv[1]
    if cmd == "add":
        if len(sys.argv) < 3:
            print("用法: add <result_id> [备注]")
            return
        result_id = int(sys.argv[2])
        note = sys.argv[3] if len(sys.argv) > 3 else ""
        add_row(result_id, note)
    elif cmd == "list":
        list_rows()
    elif cmd == "export":
        export_summary()
    else:
        print(f"未知命令: {cmd}")
        print(__doc__)


if __name__ == "__main__":
    main()
