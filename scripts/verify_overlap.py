#!/usr/bin/env python3
"""栖息地重叠图验收脚本：对照任务书场景逐项核对。

场景：map_ht3 盐泥界线已正式核验并送审（泥质），HT4 接班后收到重叠的砂质
沉积样，两图层对杭州湾北岸 P5 地块底质判读冲突。制图员通过重叠图领取 P5
异议单并办理发布：先沿原测线发布、另一个图层加挂待复查、派给沉积组重测。
"""
from __future__ import annotations

import json
import sys
import urllib.request

BASE = "http://127.0.0.1:8000/api"
FAILURES: list[str] = []
CHECKS = [0]


def req(method: str, path: str, payload: dict | None = None):
    body = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        f"{BASE}{path}", data=body, method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request) as resp:
        return json.loads(resp.read())


def get(path: str):
    return req("GET", path)


def action(module: str, entry_id: int, name: str):
    return req("POST", f"/{module}/{entry_id}/actions", {"action": name})


def check(label: str, ok: bool, detail: str = ""):
    CHECKS[0] += 1
    mark = "✓" if ok else "✗"
    print(f"  {mark} {label}" + (f" —— {detail}" if detail else ""))
    if not ok:
        FAILURES.append(label)


def main():
    print("== 1. 初始状态：map_ht3 原样记泥质、盐泥界线已送审 ==")
    ht3 = get("/habitat_map/5")
    check("map_ht3 底质类型为泥质", ht3.get("底质类型") == "泥质")
    check("map_ht3 已送审（已绘制）", ht3.get("status") == "已绘制")
    check("map_ht3 测线 SL-HT3 正式核验",
          ht3.get("测线编号") == "SL-HT3" and ht3.get("测线核验") == "正式核验")
    ht4 = get("/habitat_map/6")
    check("HT4 接班图层判读砂质", ht4.get("底质类型") == "砂质")

    print("== 2. 给 HT4 送一份重叠的砂质样（覆盖 P5） ==")
    created = req("POST", "/sediment_analysis", {"values": {
        "采样站点": "杭州湾北岸HT4区", "采样深度": "0-10cm",
        "粒度组成": "砂70%粉砂20%粘土10%", "有机碳含量": "0.61%",
        "重金属指标": "Cu 14mg/kg", "分析人": "吴地质", "分析日期": "2026-12-03",
        "备注说明": "HT4新沉积取样，覆盖地块P5，归属图层HT4 接班图层",
    }})
    check("砂质样登记成功", created.get("ok"), created.get("message", ""))
    sand_id = created["entry"]["id"]

    print("== 3. 同一时刻回到已送审的 map_ht3 ==")
    ht3 = get("/habitat_map/5")
    check("map_ht3 仍为已绘制（送审态不被取样打断）", ht3.get("status") == "已绘制")

    print("== 4. 通过重叠图领取 P5 异议单 ==")
    overlap = get("/habitat_overlap?size=50")
    tickets = [t for t in overlap["items"]
               if t["所属海域"] == "杭州湾北岸" and t["地块编号"] == "P5"]
    check("P5 异议单在重叠图上（且只有一份）", len(tickets) == 1,
          f"实际 {len(tickets)} 份")
    ticket = tickets[0]
    tid = ticket["id"]
    check("异议单待领取", ticket["status"] == "待领取")
    check("原测线判读=泥质 / 新取样判读=砂质",
          ticket["原测线判读"] == "泥质" and ticket["新取样判读"] == "砂质")
    check("涉及两个图层", "map_ht3" in ticket["涉及图层"] and "HT4" in ticket["涉及图层"])
    other_sea = [t for t in overlap["items"] if t["地块编号"] == "P5"
                 and t["所属海域"] != "杭州湾北岸"]
    check("象山港同号 P5 不被立为本地异议（样品与当地图层一致）", not other_sea)

    res = action("habitat_overlap", tid, "领取异议单")
    check("领取异议单 → 核验中", res["ok"] and res["entry"]["status"] == "核验中",
          res.get("message", ""))

    print("== 5. 办发布：先沿原测线发布 ==")
    res = action("habitat_overlap", tid, "沿原测线发布")
    check("沿原测线发布成功，异议单办结", res["ok"] and res["entry"]["status"] == "已办结",
          res.get("message", ""))
    entry = res["entry"]
    check("本轮结论=泥质，同轮唯一一份", entry["本轮结论"] == "泥质")
    check("结论溯源到原测线 SL-HT3", entry["结论溯源"] == "原测线SL-HT3",
          entry["结论溯源"])
    check("复查挂起记录 HT4 砂质判读", "HT4" in entry["复查挂起"] and "砂质" in entry["复查挂起"],
          entry["复查挂起"])
    check("复查挂起不含已发布的原测线图层", "map_ht3" not in entry["复查挂起"],
          entry["复查挂起"])
    retest_no = entry["复测单号"]
    check("已生成复测单号", retest_no.startswith("RT-"), retest_no)

    ht3 = get("/habitat_map/5")
    check("map_ht3 沿原测线发布（已发布）", ht3.get("status") == "已发布")
    ht4 = get("/habitat_map/6")
    check("另一个图层 HT4 加挂待复查（待更新）", ht4.get("status") == "待更新")

    sediments = get("/sediment_analysis?size=200")["items"]
    retest_rows = [s for s in sediments if retest_no in s.get("备注说明", "")]
    check("沉积组收到 P5 复测请求", len(retest_rows) == 1)
    if retest_rows:
        row = retest_rows[0]
        check("复测取样回到实际归属的图层海区（杭州湾北岸）",
              "杭州湾北岸" in row["采样站点"], row["采样站点"])
        check("复测请求归属 HT4 且待分析",
              "HT4" in row["备注说明"] and row["status"] == "待分析")

    print("== 6. 重开详情页：原测线、各自样品、曾用判读都在 ==")
    detail = get(f"/habitat_overlap/{tid}")
    layers = detail.get("_layers", [])
    check("详情可打开原测线（SL-HT3 正式核验）",
          any(l.get("测线编号") == "SL-HT3" and l.get("测线核验") == "正式核验"
              for l in layers))
    sample_ids = [s["id"] for s in detail.get("_samples", [])]
    check("各自样品含 HT4 砂质样与复测请求",
          sand_id in sample_ids and any(r["id"] in sample_ids for r in retest_rows))
    check("象山港同号 P5 样品不替本地定图（不在详情里）", 6 not in sample_ids)
    history = detail.get("_history", [])
    check("实际曾使用的判读可追溯",
          any(h.get("判读") == "泥质" and "SL-HT3" in h.get("溯源", "") for h in history))

    print("== 7. 同轮只有一份可发布结论 ==")
    res = action("habitat_overlap", tid, "沿原测线发布")
    check("已办结的异议单不能重复沿原测线发布", not res["ok"], res.get("message", ""))
    res = action("habitat_map", 6, "发布图层")
    check("HT4 砂质与本轮泥质结论冲突，直接发布被拦", not res["ok"],
          res.get("message", ""))
    res = action("habitat_map", 5, "发布图层")
    check("正式核验过的旧测线允许保留并直接发布", res["ok"], res.get("message", ""))

    print("== 8. 沉积组办理复测，制图员开启新一轮后登记复测结论 ==")
    rt_id = retest_rows[0]["id"]
    for step in ("开始分析", "提交结果", "复核通过"):
        res = action("sediment_analysis", rt_id, step)
        check(f"复测请求{step}", res["ok"], res.get("message", ""))
    res = action("habitat_overlap", tid, "登记复测结论")
    check("已办结轮次不能再登记复测结论", not res["ok"], res.get("message", ""))

    res = action("habitat_overlap", tid, "开启新一轮")
    check("开启新一轮 → 待领取", res["ok"] and res["entry"]["status"] == "待领取",
          res.get("message", ""))
    check("新一轮清空上轮结论与复测单号",
          res["entry"]["本轮结论"] == "" and res["entry"]["复测单号"] == "")
    res = action("habitat_overlap", tid, "领取异议单")
    check("新一轮重新领取", res["ok"] and res["entry"]["status"] == "核验中")
    res = action("habitat_overlap", tid, "暂停复核")
    check("复核未定稿允许暂停", res["ok"] and res["entry"]["status"] == "已暂停")
    res = action("habitat_overlap", tid, "恢复核验")
    check("暂停后可恢复核验", res["ok"] and res["entry"]["status"] == "核验中")
    res = action("habitat_overlap", tid, "加挂待复查")
    check("加挂待复查 → 待复核", res["ok"] and res["entry"]["status"] == "待复核")
    res = action("habitat_overlap", tid, "派单复测")
    check("派单复测生成新复测单", res["ok"] and res["entry"]["复测单号"].startswith("RT-"),
          res.get("message", ""))
    retest2 = res["entry"]["复测单号"]
    check("新复测单号不同于上一轮", retest2 != retest_no, retest2)

    res = action("habitat_overlap", tid, "登记复测结论")
    check("复测未有已复核结果时不能登记结论", not res["ok"], res.get("message", ""))

    sediments = get("/sediment_analysis?size=200")["items"]
    rt2_row = next(s for s in sediments if retest2 in s.get("备注说明", ""))
    check("第二轮复测请求仍回到杭州湾北岸", "杭州湾北岸" in rt2_row["采样站点"])
    result = req("POST", "/sediment_analysis", {"values": {
        "采样站点": "杭州湾北岸", "采样深度": "0-10cm",
        "粒度组成": "粉砂60%粘土30%砂10%", "有机碳含量": "0.72%",
        "重金属指标": "Cu 16mg/kg", "分析人": "周沉积", "分析日期": "2026-12-03",
        "备注说明": f"复测单{retest2}结果：杭州湾北岸P5地块复测为泥质",
    }})
    result_id = result["entry"]["id"]
    for step in ("开始分析", "提交结果", "复核通过"):
        action("sediment_analysis", result_id, step)
    res = action("habitat_overlap", tid, "登记复测结论")
    check("登记复测结论 → 已办结", res["ok"] and res["entry"]["status"] == "已办结",
          res.get("message", ""))
    check("本轮结论=泥质，溯源复测单",
          res["entry"]["本轮结论"] == "泥质" and res["entry"]["结论溯源"] == f"复测单{retest2}",
          f"{res['entry']['本轮结论']} / {res['entry']['结论溯源']}")
    check("复测裁定后复查挂起清空", res["entry"]["复查挂起"] == "")

    print("== 9. 制图员回到原发布请求继续办理 ==")
    res = action("habitat_map", 5, "发布图层")
    check("map_ht3 发布请求仍可办理", res["ok"], res.get("message", ""))
    res = action("habitat_map", 6, "发布图层")
    check("HT4 判读与结论不一致仍被拦（同轮唯一结论）", not res["ok"],
          res.get("message", ""))
    detail = get(f"/habitat_overlap/{tid}")
    check("两轮判读历史均可查", len(detail.get("_history", [])) >= 2,
          f"{len(detail.get('_history', []))} 条")

    print()
    if FAILURES:
        print(f"未通过 {len(FAILURES)}/{CHECKS[0]} 项：")
        for item in FAILURES:
            print(f"  - {item}")
        return 1
    print(f"全部 {CHECKS[0]} 项核对通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
