#!/usr/bin/env python3
"""存量 user_facts.topic 字段 LLM 批量回填脚本。

使用方法(在服务器上跑):
  cd /opt/pipi-test/web
  source .env
  python3 backfill_facts_topic.py

逻辑:
1. 拉所有 topic='' 的 active facts,按 persona_id 分组
2. 每个 persona 一次性把 fact_value 列表喂给 LLM,要求逐条返回 topic
3. UPDATE 写回 DB
"""
import os
import sys
import json
import re
import time
import pymysql
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pipi_api
from interface_profiles import load_profile

VALID_TOPICS = set(load_profile("pipi")["fact_taxonomy"]["valid_topics"])
TOPIC_ENUM_STR = "/".join(load_profile("pipi")["fact_taxonomy"]["valid_topics"])

SYSTEM_PROMPT = f"""你是事实分类器。从下列用户事实列表逐条归类到 topic 枚举。
topic 枚举: {TOPIC_ENUM_STR}

枚举说明:
- commute(通勤: 地铁/公交/路线/通勤方式/路上)
- food(饮食: 饮品/食物/偏好/忌口/外卖)
- work(工作: 职业/公司/同事/加班/改稿/老板)
- family(家庭: 父母/兄弟姐妹/家庭关系)
- partner(伴侣: 对象/恋爱/感情/前任)
- pet(宠物: 名字/品种/行为)
- housing(居住: 房租/室友/位置/小区)
- hobby(爱好: 娱乐/运动/创作/游戏)
- emotion(情绪: 疲惫/烦躁/开心/焦虑/担忧)
- health(健康: 症状/睡眠/运动/不适)
- finance(财务: 收入/支出/房贷/工资)
- social(社交: 朋友/同事聚餐/团建/聚会)
- education(教育: 学校/学历/学习/考试)
- milestone(里程碑: 生日/纪念日/成就/毕业)
- preference(偏好: 品牌/颜色/风格/口味,与 food 区分:偏好是抽象喜好,food 是具体饮食)
- other(以上都不属于)

选择规则: 按 fact_value 描述的核心主题归类,跨多个主题时选最主要的。
返回严格 JSON 数组(无 markdown 代码块): [{{"id": 123, "topic": "commute"}}, ...]
只返回数组,不要任何其它文字。"""


def get_conn():
    return pymysql.connect(
        host=os.environ.get("MYSQL_HOST", "127.0.0.1"),
        user=os.environ.get("MYSQL_USER", "pipi"),
        passwd=os.environ.get("MYSQL_PASSWORD", "pipi2024!"),
        db=os.environ.get("MYSQL_DB", "pipi_test"),
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
    )


def fetch_facts_to_backfill(conn):
    """按 persona_id 分组拉 topic='' 的 active facts。"""
    cur = conn.cursor()
    cur.execute(
        "SELECT id, persona_id, category, fact_key, entity_name, fact_value "
        "FROM user_facts WHERE is_active=1 AND (topic='' OR topic IS NULL) "
        "ORDER BY persona_id, id"
    )
    rows = cur.fetchall()
    cur.close()
    grouped = {}
    for r in rows:
        pid = r["persona_id"]
        grouped.setdefault(pid, []).append({
            "id": r["id"], "category": r["category"], "fact_key": r["fact_key"],
            "entity_name": r["entity_name"] or "", "fact_value": r["fact_value"],
        })
    return grouped


def classify_batch(facts):
    """调 LLM 给一批 facts 打 topic。返回 {id: topic}。"""
    lines = []
    for f in facts:
        en_tag = f"[{f['entity_name']}]" if f["entity_name"] else ""
        lines.append(
            f"{f['id']} | {f['category']}.{f['fact_key']}{en_tag} | {f['fact_value']}"
        )
    user_prompt = "事实列表(id | category.fact_key[entity_name] | fact_value):\n" + "\n".join(lines)
    try:
        result_text = pipi_api.call_llm_simple(
            SYSTEM_PROMPT, user_prompt,
            timeout=60, temperature=0.0, max_tokens=4000,
        )
    except Exception as e:
        print(f"[ERROR] LLM call failed: {e}")
        return {}

    if not result_text:
        return {}
    match = re.search(r'\[.*\]', result_text, re.DOTALL)
    if not match:
        print(f"[ERROR] no JSON array in response: {result_text[:200]}")
        return {}
    try:
        items = json.loads(match.group())
    except (json.JSONDecodeError, ValueError) as e:
        print(f"[ERROR] JSON parse failed: {e}; raw: {result_text[:200]}")
        return {}

    out = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        fid = item.get("id")
        topic = (item.get("topic") or "").strip().lower()
        if not fid or topic not in VALID_TOPICS:
            continue
        out[fid] = topic
    return out


def update_topics(conn, id_to_topic):
    cur = conn.cursor()
    for fid, topic in id_to_topic.items():
        cur.execute("UPDATE user_facts SET topic=%s WHERE id=%s", (topic, fid))
    conn.commit()
    cur.close()


def process_persona(pid, facts):
    """处理一个 persona 的全部 facts。返回成功条数。"""
    done = 0
    conn = get_conn()
    try:
        for i in range(0, len(facts), 50):
            batch = facts[i:i+50]
            id_to_topic = classify_batch(batch)
            miss = len(batch) - len(id_to_topic)
            if miss:
                # 漏的兜底 other
                for f in batch:
                    if f["id"] not in id_to_topic:
                        id_to_topic[f["id"]] = "other"
            update_topics(conn, id_to_topic)
            done += len(batch)
            if done % 200 == 0 or done == len(facts):
                print(f"[BACKFILL] persona={pid} progress: {done}/{len(facts)}", flush=True)
            time.sleep(0.3)
    finally:
        conn.close()
    return done


def main():
    if not os.environ.get("EXTRACT_LLM_KEY"):
        print("ERROR: EXTRACT_LLM_KEY 未配置,请先 source .env")
        sys.exit(1)
    conn = get_conn()
    grouped = fetch_facts_to_backfill(conn)
    conn.close()
    total_personas = len(grouped)
    total_facts = sum(len(v) for v in grouped.values())
    print(f"[BACKFILL] {total_personas} personas, {total_facts} facts to backfill")
    if total_facts == 0:
        print("[BACKFILL] nothing to do")
        return

    # 并行 8 个 persona 同时跑(LLM proxy 应能承受)
    overall_done = 0
    with ThreadPoolExecutor(max_workers=8, thread_name_prefix="backfill") as ex:
        futures = {ex.submit(process_persona, pid, facts): pid for pid, facts in grouped.items()}
        for fut in as_completed(futures):
            pid = futures[fut]
            try:
                done = fut.result()
                overall_done += done
                print(f"[BACKFILL] persona={pid} finished, done={done}, overall={overall_done}/{total_facts}", flush=True)
            except Exception as e:
                print(f"[BACKFILL ERROR] persona={pid}: {e}", flush=True)

    print(f"\n[BACKFILL] finished, {overall_done} facts updated")


if __name__ == "__main__":
    main()
