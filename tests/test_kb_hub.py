import csv
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
COMPILE = Path(os.environ.get("CEK_SCRIPTS", str(HERE.parent / "compile-enterprise-knowledge" / "scripts")))
sys.path.insert(0, str(HERE / "scripts"))
sys.path.insert(0, str(COMPILE))

import kb_hub  # noqa: E402
import progress_card  # noqa: E402


def write_listing(record: Path, root: Path, rows: list[tuple[str, int]]) -> None:
    record.mkdir(parents=True, exist_ok=True)
    (record / "初筛设置.json").write_text(json.dumps({"roots": {"R1": str(root)}}), encoding="utf-8")
    with (record / "初筛清单.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["根目录", "相对位置", "字节数", "所属压缩包"])
        w.writeheader()
        for rel, size in rows:
            w.writerow({"根目录": "R1", "相对位置": rel, "字节数": size, "所属压缩包": ""})


class HubTests(unittest.TestCase):
    def test_raw_check_top_level_by_default_deep_on_demand(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            raw, record = Path(tmp) / "raw", Path(tmp) / "rec"
            (raw / "产品").mkdir(parents=True)
            (raw / "产品" / "a.pdf").write_bytes(b"12345")
            (raw / "简介.docx").write_bytes(b"123")
            (raw / "Thumbs.db").write_bytes(b"x")
            write_listing(record, raw, [("产品/a.pdf", 5), ("简介.docx", 3), ("Thumbs.db", 1)])
            roots = kb_hub.record_roots(record)
            self.assertEqual(kb_hub.raw_changes(record, roots), {"added": 0, "changed": 0, "missing": 0, "depth": "top"})
            (raw / "20261212补充").mkdir()
            (raw / "20261212补充" / "新画册.pdf").write_bytes(b"x")
            (raw / "空文件夹").mkdir()
            (raw / "产品" / "b.pdf").write_bytes(b"x")  # deep change: only --deep-raw-check sees it
            self.assertEqual(kb_hub.raw_changes(record, roots)["added"], 1)
            self.assertEqual(kb_hub.raw_changes(record, roots, deep=True)["added"], 2)

    def test_summary_is_used_until_the_vault_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "P-012_甲知识库"
            state = vault / kb_hub.STATE
            state.mkdir(parents=True)
            (state / "kb-config.json").write_text("{}", encoding="utf-8")
            time.sleep(0.05)
            summary = {"schema": kb_hub.SUMMARY_SCHEMA}
            (state / "kb-summary.json").write_text(json.dumps(summary), encoding="utf-8")
            self.assertTrue(kb_hub.summary_fresh(vault, summary))
            time.sleep(0.05)
            feedback = vault / "05_数据与审核/10_确认网页与反馈/交付客户"
            feedback.mkdir(parents=True)
            (feedback / "回传.json").write_text("{}", encoding="utf-8")
            self.assertFalse(kb_hub.summary_fresh(vault, summary))

    def test_progress_card_on_published_vault_shows_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "_进度"
            progress_card.write_card(root, "P-008", {"company": "示例公司", "status": "需人处理", "stage": "阶段2"})
            progress_card.write_card(root, "P-020", {"company": "外组", "status": "已发布"})
            rows = [{**kb_hub.blank_row("示例公司", "九组", ""), "id": "P-008", "status": "已发布·极速版",
                     "published": "2026-01-01 00:00", "light": "yellow"}]
            kb_hub.apply_progress_cards(rows, {"progress_roots": [str(root)]})
            self.assertIn("更新停下等人处理", rows[0]["update_note"])
            self.assertEqual(rows[0]["light"], "yellow")  # paused for a person, not failed
            self.assertEqual(rows[1]["status"], "已发布（未纳入扫描）")
            piles = kb_hub.triage(rows, r"C:\s")
            self.assertTrue(any("更新停下等人处理" in x["why"] and x.get("sub") in ("review", "raw_update") for x in piles["specialist"]))
            raw_row = {**kb_hub.blank_row("甲", "九组", ""), "id": "P-099", "owner": "负责人甲", "status": "已发布·完整版",
                       "mode": "完整版", "raw_change": {"added": 1, "changed": 0, "missing": 0},
                       "issues": ["原始资料有变化：新增 1 项（第一层）"]}
            raw_piles = kb_hub.triage([raw_row], r"C:\s")
            self.assertEqual(raw_piles["optimizer"], [])
            self.assertEqual(raw_piles["specialist"][0]["sub"], "raw_update")
            self.assertIn("要增量更新知识库", raw_piles["specialist"][0]["why"])

    def test_card_older_than_last_publish_is_ignored_and_idle_card_stalls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "_进度"
            progress_card.write_card(root, "P-008", {"company": "示例公司", "status": "建库中", "stage": "阶段 5"})
            progress_card.write_card(root, "P-030", {"company": "放弃了", "status": "建库中", "stage": "阶段 2"})
            progress_card.write_card(root, "P-031", {"company": "正在做", "status": "建库中", "stage": "阶段 3"})
            for name in ("P-030", "P-008"):
                path = next(root.glob(f"{name}__*.json"))
                card = json.loads(path.read_text("utf-8"))
                card["updated_at"] = "2026-01-01T10:00:00"
                path.write_text(json.dumps(card), "utf-8")
            rows = [{**kb_hub.blank_row("示例公司", "九组", ""), "id": "P-008", "status": "已发布·极速版",
                     "published": "2026-01-02 09:00", "light": "yellow"}]
            kb_hub.apply_progress_cards(rows, {"progress_roots": [str(root)]})
            by_id = {r["id"]: r for r in rows}
            self.assertNotIn("update_note", by_id["P-008"])  # published again after the card: nothing is running
            self.assertEqual((by_id["P-030"]["status"], by_id["P-030"]["light"]), (kb_hub.STALLED, "yellow"))
            self.assertEqual(by_id["P-031"]["status"], "建库中")
            piles = kb_hub.triage(rows, r"C:\s")
            self.assertTrue(any(x["id"] == "P-030" and "没动静" in x["why"] for x in piles["optimizer"]))
            self.assertFalse(any(x["id"] == "P-031" for p in piles.values() for x in p))

    def test_newest_publish_wins_over_old_release_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "P-008_示例公司知识库"
            log = vault / kb_hub.RUN_LOG
            log.mkdir(parents=True)
            (log / "release-receipt.json").write_text(json.dumps({"released_at": "2026-12-10T15:34:56", "broken_links": 3}), "utf-8")
            (log / "compile-enterprise-knowledge-receipt.json").write_text(json.dumps({"published_at": "20261214-114709"}), "utf-8")
            (log / "知识库构建记录.jsonl").write_text(
                json.dumps({"published_at": "20261210-153009"}) + "\n" + json.dumps({"published_at": "20261215-103332"}) + "\n", "utf-8")
            state = vault / kb_hub.STATE
            state.mkdir(parents=True)
            (state / "kb-summary.json").write_text(json.dumps({"generated_at": "2026-12-15T10:40:00", "broken_links": 0}), "utf-8")
            sys.path.insert(0, str(COMPILE))
            kb_status, check_links = kb_hub.import_kb_status(COMPILE)
            row = kb_hub.scan_vault(vault, "九组", kb_status, check_links, "2026-12", raw_check="off")
            self.assertEqual(row["published"], "2026-12-15 10:33")
            self.assertEqual(row["broken"], 0)  # kb-summary.json is newer than the batch release receipt

    def test_reply_files_compared_with_applied_list(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "P-012_甲知识库"
            feedback = vault / kb_hub.FEEDBACK
            feedback.mkdir(parents=True)
            (feedback / "确认页.html").write_text("<html></html>", "utf-8")
            first = feedback / "20261201_1_feedback.json"
            first.write_text('{"a": 1}', "utf-8")
            self.assertEqual(kb_hub.confirm_track(vault)[0], kb_hub.NEW_REPLY)
            state = vault / kb_hub.STATE
            state.mkdir(parents=True)
            (state / "applied-feedback.jsonl").write_text(
                json.dumps({"file": first.name, "sha256": kb_hub._sha256(first)}) + "\n", "utf-8")
            self.assertEqual(kb_hub.confirm_track(vault)[:3:2], (kb_hub.DONE_REPLY, []))
            (feedback / "20261210_2_feedback.json").write_text('{"b": 2}', "utf-8")
            track, _, new = kb_hub.confirm_track(vault)
            self.assertEqual((track, new), (kb_hub.NEW_REPLY, ["20261210_2_feedback.json"]))
            # A reply dropped directly in SEO-Runs/<项目>/ is found without copying into 交付客户/.
            proj_dir = Path(tmp) / "SEO-Runs" / "甲"
            rec_dir = proj_dir / "02_初筛记录"
            rec_dir.mkdir(parents=True)
            (proj_dir / "P-012-客户确认反馈-20261215.json").write_text('{"c": 3}', "utf-8")
            (proj_dir / "项目卡.json").write_text('{"project_id": "P-012"}', "utf-8")  # ignored: not a reply file
            track, _, new = kb_hub.confirm_track(vault, [str(rec_dir)])
            self.assertEqual(track, kb_hub.NEW_REPLY)
            self.assertEqual(new, ["20261210_2_feedback.json", "P-012-客户确认反馈-20261215.json"])

    def test_cus_breakdown_splits_verify_awaiting_and_unsent(self) -> None:
        row = {
            **kb_hub.blank_row("甲", "四组", ""),
            "id": "P-006", "status": "已发布·完整版", "mode": "完整版", "confirm": kb_hub.DONE_REPLY,
            "cus": 4, "cus_verify": 1, "cus_awaiting": 1, "cus_unsent": 2,
        }
        piles = kb_hub.triage([row], r"C:\s")
        # After a reply, all remaining CUS (verify + awaiting + unsent) merge into ONE specialist item.
        self.assertTrue(any("客户回传后还剩 4 个问题未结清" in x["why"] for x in piles["specialist"]))
        self.assertEqual(piles["specialist"][0]["handoff_kind"], "followup")
        self.assertEqual(piles["client"], [])
        self.assertEqual(piles["optimizer"], [])
        # Once the follow-up page is handed off via followups.json, it moves from specialist to client wait.
        handed_fu = kb_hub.triage(
            [{**row, "owner": "负责人甲", "cus_unsent": 0, "cus": 2}],
            r"C:\s",
            followups={"P-006": {"at": "2026-12-16", "to": "负责人甲", "note": ""}},
        )
        self.assertEqual(handed_fu["specialist"], [])
        self.assertEqual(handed_fu["client"][0]["handoff_kind"], "followup")
        self.assertIn("二轮追问已交优化师（12-16），2 个追问等客户回复", handed_fu["client"][0]["why"])
        # Before any reply, an exported page with unsent items stays in optimizer until handed off.
        exported_unreplied = kb_hub.triage([{**row, "confirm": "已出页", "cus_verify": 0, "cus_awaiting": 0, "cus": 2}], r"C:\s")
        self.assertTrue(any("确认页已出（2 个问题），待发给优化师" in x["why"] for x in exported_unreplied["optimizer"]))
        self.assertEqual(exported_unreplied["optimizer"][0]["sub"], "confirm")
        # Once handed off via followups.json, an exported page moves from optimizer to client wait.
        handed = kb_hub.triage(
            [{**row, "confirm": "已出页", "cus_verify": 0, "cus_awaiting": 0, "cus": 2}],
            r"C:\s",
            followups={"P-006": {"at": "2026-12-16", "to": "负责人甲", "note": ""}},
        )
        self.assertEqual(handed["optimizer"], [])
        self.assertEqual(handed["client"][0]["sub"], "handoff")
        self.assertIn("已交优化师（12-16），2 个问题等客户回复", handed["client"][0]["why"])
        no_page = kb_hub.triage([{**row, "confirm": "未出页"}], r"C:\s")
        self.assertTrue(any("2 个问题待问客户（未出确认页）" in x["why"] for x in no_page["optimizer"]))
        never = kb_hub.triage([{**row, "confirm": "已出页", "cus_verify": 0, "cus_unsent": 0, "cus": 1}], r"C:\s")
        self.assertTrue(any("确认页已发，1 个问题等客户回复" in x["why"] for x in never["client"]))
        express_row = {**kb_hub.blank_row("乙", "三组", ""), "id": "P-014", "status": "已发布·极速版", "mode": "极速版",
                       "confirm": "未出页", "cus": 2, "cus_unsent": 2}
        exp_piles = kb_hub.triage([express_row], r"C:\s")
        self.assertEqual(exp_piles["optimizer"][0]["sub"], "express_note")
        self.assertTrue(any("无需看图，待补内部决策页与客户确认页" in x["why"] for x in exp_piles["specialist"]))
        self.assertEqual(kb_hub.build_mode({"express_mode": True}, {}, 0), "极速版")
        self.assertEqual(kb_hub.build_mode({"page_check": {"skip": "极速版暂跳过看图核对，二期可补全"}}, {}, 0), "极速版")
        self.assertEqual(kb_hub.build_mode({}, {}, 0), "完整版")
        unbuilt = kb_hub.blank_row("丙企业知识库(2)", "四组", r"\\s\raw\丙")
        self.assertEqual(unbuilt["short"], "丙")
        fresh_unbuilt = {**unbuilt, "raw_uploaded": "2026-12-14", "raw_age_days": 2}
        fresh_piles = kb_hub.triage([fresh_unbuilt], r"C:\s")
        self.assertEqual(fresh_piles["optimizer"][0]["sub"], "unbuilt")
        self.assertEqual(fresh_piles["optimizer"][0]["raw"], r"\\s\raw\丙")
        overdue_unbuilt = {**unbuilt, "raw_uploaded": "2026-12-01", "raw_age_days": 15}
        overdue_piles = kb_hub.triage([overdue_unbuilt], r"C:\s")
        self.assertEqual(overdue_piles["optimizer"], [])
        self.assertEqual(overdue_piles["specialist"][0]["sub"], "unbuilt_overdue")
        self.assertEqual(overdue_piles["specialist"][0]["raw"], r"\\s\raw\丙")
        self.assertIn("已放 15 天未建库", overdue_piles["specialist"][0]["why"])

    def test_followups_persist_and_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            kb_hub.update_followup(out, "P-005", to="负责人甲", note="已发待确认问题", at="2026-12-16")
            loaded = kb_hub.load_followups(out)
            self.assertEqual(loaded["P-005"]["to"], "负责人甲")
            kb_hub.update_followup(out, "P-005", clear=True)
            self.assertEqual(kb_hub.load_followups(out), {})

    def test_round1_followup_does_not_mask_replied_leftovers(self) -> None:
        # P-014 / P-012 case: round-1 page was handed off on 12-17, client replied & processed on 12-18,
        # no round-2 page exists yet -> must route to specialist review, NOT client wait.
        replied_row = {
            **kb_hub.blank_row("汇丰华通", "五组", ""),
            "id": "P-012", "owner": "王禹琦", "status": "已发布·完整版", "mode": "完整版",
            "confirm": kb_hub.DONE_REPLY, "confirm_pages": ["汇丰华通-客户确认页.html"],
            "confirm_applied_count": 1, "confirm_last_reply": "2026-12-18",
            "cus": 3, "cus_verify": 2, "cus_unsent": 1,
        }
        old_fu = {"P-012": {"at": "2026-12-17", "to": "王禹琦", "note": "在看板标记已通知"}}
        piles = kb_hub.triage([replied_row], r"C:\s", followups=old_fu)
        self.assertEqual(piles["client"], [])
        self.assertEqual(len(piles["specialist"]), 1)
        self.assertIn("已回传（12-18），还剩 3 个问题未结清", piles["specialist"][0]["why"])
        # Generating a round-2 HTML without a new handoff after the reply must NOT treat the old 12-17 follow-up as round-2 handoff;
        # instead it routes to optimizer/confirm ("二轮追问页已出，待发给优化师").
        round2_row = {**replied_row, "confirm_pages": ["汇丰华通-客户确认页.html", "汇丰华通-二轮追问.html"]}
        piles_not_sent = kb_hub.triage([round2_row], r"C:\s", followups=old_fu)
        self.assertEqual(piles_not_sent["client"], [])
        self.assertEqual(piles_not_sent["specialist"], [])
        self.assertEqual(len(piles_not_sent["optimizer"]), 1)
        self.assertIn("二轮追问页已出", piles_not_sent["optimizer"][0]["why"])
        # Explicit round-2 note ("二轮追问页已发") still moves to client wait even if dated before/on reply.
        piles_explicit = kb_hub.triage([round2_row], r"C:\s", followups={"P-012": {"at": "2026-12-17", "to": "王禹琦", "note": "二轮追问页已发"}})
        self.assertEqual(len(piles_explicit["client"]), 1)
        # Once a round-2 follow-up page is added and handed off after the reply, it moves to client wait.
        piles2 = kb_hub.triage([round2_row], r"C:\s", followups={"P-012": {"at": "2026-12-20", "to": "王禹琦", "note": "二轮追问页已发"}})
        self.assertEqual(piles2["specialist"], [])
        self.assertEqual(len(piles2["client"]), 1)
        self.assertEqual(piles2["client"][0]["handoff_kind"], "followup")
        self.assertIn("二轮追问已交优化师（12-20），3 个追问等客户回复", piles2["client"][0]["why"])

    def test_project_card_group_moves_vault_out_of_shared_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            record = root / "SEO-Runs" / "乙" / "02_初筛记录"
            record.mkdir(parents=True)
            (record / "项目卡.json").write_text(json.dumps(
                {"schema": "project-card.v1", "project_id": "P-002", "group": "一组(测试)", "owner": "负责人甲"}), "utf-8")
            state = root / "公共目录" / "P-002_乙知识库" / kb_hub.STATE
            state.mkdir(parents=True)
            (state / "run-info.json").write_text(json.dumps({"packages": [str(record)]}), "utf-8")
            cfg = {"compile_scripts": str(COMPILE), "raw_roots": [], "groups": [
                {"name": "公共目录", "vault_root": str(root / "公共目录")},
                {"name": "一组(测试)", "vault_root": str(root / "一组")}]}
            kb_hub.scan(cfg, root / "out", raw_check="off")
            row = json.loads((root / "out" / "hub-index.json").read_text("utf-8"))["rows"][0]
            self.assertEqual((row["group"], row["folder_group"], row["owner"]), ("一组(测试)", "公共目录", "负责人甲"))
            self.assertIn("P-002", (root / "out" / "一组(测试)看板.html").read_text("utf-8"))
            main_html = (root / "out" / "总看板.html").read_text("utf-8")
            self.assertIn("复制整堆指令", main_html)
            self.assertIn("index_path", main_html)

    def test_names_differ_but_project_card_links_raw_folder_and_batch_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / "原始资料" / "批量测试-五组" / "示例公司知识库"
            raw.mkdir(parents=True)
            (raw / "画册.pdf").write_bytes(b"x")
            record = root / "SEO-Runs" / "示例公司知识库" / "02_初筛记录"
            record.mkdir(parents=True)
            (record / "项目卡.json").write_text(json.dumps({
                "schema": "project-card.v1", "project_id": "P-013", "company": "示例电子", "group": "五组",
                "owner": "负责人乙", "raw_dirs": [str(raw)]}, ensure_ascii=False), "utf-8")
            batch = root / "SEO-Runs" / "_批量建库记录" / "2026-12-15_153929_负责人乙"
            batch.mkdir(parents=True)
            (batch / "03_批量建库报告.json").write_text(json.dumps({"generated_at": "2026-12-15 16:45", "projects": [
                {"项目ID": "P-013", "公司名": "示例电子", "状态": "需人处理", "阶段": "阶段2", "问题类别": "官网",
                 "说明": 'File "C:\\x\\request.py", line 1366, in https_open'}]}, ensure_ascii=False), "utf-8")
            cfg = {"compile_scripts": str(COMPILE), "groups": [{"name": "五组(测试)", "vault_root": str(root / "知识库" / "五组")}],
                   "record_roots": [str(root / "SEO-Runs")], "batch_report_roots": [str(root / "SEO-Runs" / "_批量建库记录")],
                   "raw_roots": [{"path": str(root / "原始资料"), "containers": {"批量测试-五组": "五组(测试)"}}]}
            kb_hub.scan(cfg, root / "out", raw_check="off")
            rows = json.loads((root / "out" / "hub-index.json").read_text("utf-8"))["rows"]
            self.assertEqual(len(rows), 1)  # one project, not 示例公司知识库 + 示例电子
            row = rows[0]
            self.assertEqual((row["id"], row["group"], row["owner"], row["status"], row["light"]),
                             ("P-013", "五组(测试)", "负责人乙", kb_hub.STUCK, "yellow"))
            self.assertIn("程序报错", row["build_note"])
            self.assertNotIn("request.py", row["build_note"])

    def test_share_root_finds_new_group_workspace_without_config_edits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = Path(tmp)
            (s / "知识库" / "六号测试组").mkdir(parents=True)  # a folder nobody added to the config
            (s / "知识库" / "3组" / "P-020_丙知识库").mkdir(parents=True)
            raw = s / "原始资料" / "批量测试-三组" / "丁公司"
            raw.mkdir(parents=True)
            (raw / "a.pdf").write_bytes(b"x")
            progress_card.write_card(s / "_进度" / "三组", "P-021", {"company": "戊", "group": "三组", "status": "建库中"})
            cfg = {"compile_scripts": str(COMPILE), "share_root": str(s), "groups": [{"name": "三组(测试)"}]}
            kb_hub.scan(cfg, s / "out", raw_check="off")
            data = json.loads((s / "out" / "hub-index.json").read_text("utf-8"))
            by = {r["id"] or r["short"]: r for r in data["rows"]}
            self.assertEqual(data["errors"], [])
            self.assertEqual(by["P-020"]["group"], "三组(测试)")  # 知识库\3组 found and resolved
            self.assertEqual(by["丁公司"]["group"], "三组(测试)")  # 批量测试-三组 recognised as a group folder
            self.assertEqual((by["P-021"]["status"], by["P-021"]["group"]), ("建库中", "三组(测试)"))  # _进度\三组
            self.assertTrue((s / "out" / "六号测试组看板.html").exists())

    def test_unreachable_share_root_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {"compile_scripts": str(COMPILE), "share_root": str(Path(tmp) / "gone"), "groups": [{"name": "一组"}]}
            result = kb_hub.scan(cfg, Path(tmp) / "out", raw_check="off")
            self.assertTrue(any("共享盘连不上" in e for e in result["errors"]))

    def test_group_names_written_differently_resolve_to_one_group(self) -> None:
        resolve = kb_hub.group_resolver({"groups": [{"name": "五组(测试)", "vault_root": ""}]})
        self.assertEqual({resolve(n) for n in ("五组", "5组", "第五组", "五组（测试）", "五组(测试)")}, {"五组(测试)"})
        self.assertEqual(resolve("网站组"), "网站组")

    def test_group_without_libraries_yet_is_not_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "知识库").mkdir()
            (root / "_进度").mkdir()
            cfg = {"compile_scripts": str(COMPILE),
                   "groups": [{"name": "一组(测试)", "vault_root": str(root / "知识库" / "批量测试-一组")}],
                   "progress_roots": [str(root / "_进度" / "一组(测试)")], "raw_roots": []}
            out = root / "out"
            result = kb_hub.scan(cfg, out)
            self.assertEqual(result["errors"], [])
            self.assertTrue((out / "一组(测试)看板.html").exists())

    def test_offline_group_does_not_hide_healthy_group_or_mark_raw_unbuilt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "online" / "P-002_乙知识库").mkdir(parents=True)
            (root / "raw" / "甲公司").mkdir(parents=True)
            gone = root / "unreachable-share"  # the parent is missing too: an outage, not a group without libraries
            cfg = {"compile_scripts": str(COMPILE), "groups": [
                {"name": "甲组", "vault_root": str(gone / "offline")},
                {"name": "乙组", "vault_root": str(root / "online")}],
                "raw_roots": [{"path": str(gone / "missing-raw")}, {"path": str(root / "raw"), "group": "甲组"}],
                "progress_roots": [str(gone / "missing-progress")], "claim_root": str(root / "missing-claims"),
                "batch_report_roots": [str(gone / "missing-reports")]}
            out = root / "out"
            result = kb_hub.scan(cfg, out)
            data = json.loads((out / "hub-index.json").read_text("utf-8"))
            self.assertEqual(result["rows"], 2)
            self.assertEqual(len(data["errors"]), 5)
            self.assertEqual(data["claims"], {})
            self.assertEqual(next(r for r in data["rows"] if r["group"] == "甲组")["status"], "待核实")
            self.assertTrue(next(r for r in data["rows"] if r["id"] == "P-002")["status"].startswith("已发布"))
            self.assertIn("统计不完整", (out / "甲组看板.html").read_text("utf-8"))
            self.assertTrue((out / "乙组看板.html").exists())
            blocked = root / "blocked"
            blocked.touch()
            result = kb_hub.scan(cfg, out, group_out=blocked)
            self.assertEqual(result["rows"], 2)
            self.assertIn("分组看板写入失败", (out / "hub-index.json").read_text("utf-8"))

    def test_fix_commands_have_no_cmd_only_syntax(self) -> None:
        row = {**kb_hub.blank_row("甲", "九组", ""), "id": "P-012", "status": "已发布·完整版", "broken": None,
               "vault": r"\\s\知识库\P-012_甲知识库"}
        cmds = kb_hub.triage([row], r"C:\skills\compile-enterprise-knowledge\scripts")["auto"][0]["cmds"]
        self.assertTrue(cmds and cmds[0].startswith('python "C:'))
        self.assertNotIn("cd /d", cmds[0])
        self.assertNotIn("&&", cmds[0])
        broken_with_rec = {**row, "broken": 2, "records": [r"\\s\SEO-Runs\甲\02_初筛记录"]}
        cmd_pkg = kb_hub.triage([broken_with_rec], r"C:\skills\compile-enterprise-knowledge\scripts")["auto"][0]["cmds"][0]
        self.assertIn('--package "\\\\s\\SEO-Runs\\甲\\02_初筛记录"', cmd_pkg)
        self.assertIn("--dry-run", cmd_pkg)
        broken_no_rec = {**row, "broken": 2, "records": []}
        cmd_chk = kb_hub.triage([broken_no_rec], r"C:\skills\compile-enterprise-knowledge\scripts")["auto"][0]["cmds"][0]
        self.assertIn("--check", cmd_chk)
        self.assertNotIn("--dry-run", cmd_chk)
        wiki_only = {**row, "broken": 15, "broken_links": 0, "wiki_broken": 15, "records": [r"\\s\SEO-Runs\甲\02_初筛记录"]}
        wiki_auto = kb_hub.triage([wiki_only], r"C:\skills\compile-enterprise-knowledge\scripts")["auto"][0]
        self.assertIn("--check", wiki_auto["cmds"][0])
        self.assertNotIn("--package", wiki_auto["cmds"][0])
        self.assertNotIn("--dry-run", wiki_auto["cmds"][0])
        self.assertIn("原件 0", wiki_auto["why"])
        mixed_broken = {**row, "broken": 7, "broken_links": 2, "wiki_broken": 5, "records": [r"\\s\SEO-Runs\甲\02_初筛记录"]}
        mixed_auto = kb_hub.triage([mixed_broken], r"C:\skills\compile-enterprise-knowledge\scripts")["auto"][0]
        self.assertIn("--package", mixed_auto["cmds"][0])
        self.assertIn("--dry-run", mixed_auto["cmds"][0])
        self.assertIn("原件 2 / Wiki 5", mixed_auto["why"])

    def test_group_out_priority_cli_over_config_over_out(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "out"
            cfg_rel = {"compile_scripts": str(COMPILE), "groups": [{"name": "一组"}], "raw_roots": [], "group_out": "各组看板"}
            res_rel = kb_hub.scan(cfg_rel, out, raw_check="off")
            self.assertEqual(res_rel["group_out"], str(out / "各组看板"))
            self.assertTrue((out / "各组看板" / "一组看板.html").exists())
            self.assertFalse((out / "一组看板.html").exists())

            abs_dir = root / "abs_groups"
            cfg_abs = {**cfg_rel, "group_out": str(abs_dir)}
            res_abs = kb_hub.scan(cfg_abs, out, raw_check="off")
            self.assertEqual(res_abs["group_out"], str(abs_dir))
            self.assertTrue((abs_dir / "一组看板.html").exists())

            cli_dir = root / "cli_groups"
            res_cli = kb_hub.scan(cfg_abs, out, group_out=cli_dir, raw_check="off")
            self.assertEqual(res_cli["group_out"], str(cli_dir))
            self.assertTrue((cli_dir / "一组看板.html").exists())

    def test_intake_deduplicates_by_sha_across_different_filenames(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vaults" / "P-012_测试知识库"
            (vault / kb_hub.INTERNAL_FEEDBACK).mkdir(parents=True)
            idx = root / "hub-index.json"
            idx.write_text(json.dumps({"rows": [{"id": "P-012", "short": "测试", "vault": str(vault)}]}), encoding="utf-8")
            payload = json.dumps({"schema": "governance-decisions.v1", "projectId": "P-012", "decisions": []}, ensure_ascii=False)
            inbox = root / "inbox"
            inbox.mkdir()
            f1 = inbox / "a.json"
            f2 = inbox / "renamed_copy.json"
            f1.write_text(payload, encoding="utf-8")
            f2.write_text(payload, encoding="utf-8")
            r1 = kb_hub.intake_feedback(idx, [f1], apply=True)
            self.assertEqual(r1["items"][0]["status"], "copied")
            r2 = kb_hub.intake_feedback(idx, [f2], apply=True)
            self.assertEqual(r2["items"][0]["status"], "already_exists")
            self.assertEqual(len(list((vault / kb_hub.INTERNAL_FEEDBACK).glob("*.json"))), 1)

    def test_internal_todo_group_states_fresh_missing_stale(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1) Fresh internal page (matching buildId)
            v_fresh = root / "一组" / "P-012_甲知识库"
            (v_fresh / kb_hub.INTERNAL_FEEDBACK).mkdir(parents=True)
            (v_fresh / kb_hub.INTERNAL_FEEDBACK / "P-012-内部决策页.html").write_text(
                '{"generatedAt":"2026-12-22 14:00","buildId":"b-new"}', encoding="utf-8"
            )
            m_fresh = kb_hub._internal_page_meta(v_fresh / kb_hub.INTERNAL_FEEDBACK, ["P-012-内部决策页.html"], "b-new", "2026-12-22 14:00")
            self.assertEqual(m_fresh["state"], "fresh")

            # 2) Stale internal page (older buildId)
            m_stale = kb_hub._internal_page_meta(v_fresh / kb_hub.INTERNAL_FEEDBACK, ["P-012-内部决策页.html"], "b-newer", "2026-12-22 15:00")
            self.assertEqual(m_stale["state"], "stale")

            # 3) Missing internal page
            m_miss = kb_hub._internal_page_meta(root / "none", [], "b-1", "2026-12-22 14:00")
            self.assertEqual(m_miss["state"], "missing")

            # 4) triage emits internal_todo cards for all 3 states
            rows = [
                {**kb_hub.blank_row("甲", "一组", ""), "id": "P-012", "status": "已发布·完整版", "mat": 2, "anm": 1,
                 "pending_review": {"d": 1, "t3": 0, "reference": 0, "total": 1}, "internal_page_state": "fresh",
                 "internal_page_path": str(v_fresh / kb_hub.INTERNAL_FEEDBACK / "P-012-内部决策页.html")},
                {**kb_hub.blank_row("乙", "一组", ""), "id": "P-018", "status": "已发布·极速版", "mat": 1, "anm": 0,
                 "pending_review": {"d": 0, "t3": 2, "reference": 0, "total": 2}, "internal_page_state": "missing",
                 "internal_page_path": ""},
                {**kb_hub.blank_row("丙", "一组", ""), "id": "P-019", "status": "已发布·完整版", "mat": 0, "anm": 3,
                 "pending_review": {"d": 0, "t3": 0, "reference": 0, "total": 0}, "internal_page_state": "stale",
                 "internal_page_path": "old.html"},
            ]
            piles = kb_hub.triage(rows, r"C:\s")
            it_cards = {c["id"]: c for c in piles["specialist"] if c.get("sub") == "internal_todo"}
            self.assertEqual(set(it_cards.keys()), {"P-012", "P-018", "P-019"})
            self.assertIn("MAT 2 · ANM 1 · 待审 1", it_cards["P-012"]["why"])
            self.assertIn("决策页最新", it_cards["P-012"]["why"])
            self.assertIn("尚未生成决策页", it_cards["P-018"]["why"])
            self.assertIn("决策页已过期", it_cards["P-019"]["why"])

    def test_website_fetch_health_surfaces_in_status_and_triage(self) -> None:
        import kb_status
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "P-017_测试"
            fr = vault / "02_源资料/30_官网快照/fetch-report.json"
            fr.parent.mkdir(parents=True)
            fr.write_text(json.dumps({
                "last_crawl": {
                    "fetched": 54,
                    "failed": [
                        {"url": "https://a.test/404", "error": "HTTP Error 404: Not Found"},
                        {"url": "https://a.test/p1", "error": "Read timed out"},
                        {"url": "https://a.test/p2", "error": "Read timed out"},
                        {"url": "https://a.test/p3", "error": "SSL error"},
                    ],
                    "needs_browser": ["https://a.test/js1", "https://a.test/js2", "https://a.test/js3"],
                    "hit_page_limit": True,
                }
            }, ensure_ascii=False), encoding="utf-8")
            wh = kb_status.gather_website_fetch_health(vault)
            self.assertEqual(wh, {"failed_non404": 3, "needs_browser": 3, "thin_after_browser": 0, "hit_limit": True})
            msg = kb_status.format_website_health_issue(wh)
            self.assertIn("抓取失败/超时 3 页", msg)
            self.assertIn("需浏览器补读 3 页", msg)
            self.assertIn("触达抓取上限", msg)

            row = {**kb_hub.blank_row("测试", "四组", str(vault)), "id": "P-017", "status": "已发布·完整版",
                   "broken": 0, "issues": [msg]}
            piles = kb_hub.triage([row], str(COMPILE))
            self.assertTrue(any("官网抓取不全" in c["why"] for c in piles["auto"]), piles["auto"])

    def test_raw_changes_ignores_already_acknowledged_source_missing_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / "raw"
            raw.mkdir()
            (raw / "keep.docx").write_bytes(b"abc")
            rec = root / "record"
            rec.mkdir()
            (rec / "初筛清单.csv").write_text(
                "根目录,相对位置,字节数,所属压缩包,原因代码\n"
                "R1,keep.docx,3,,default\n"
                "R1,removed_folder/old.docx,10,,source_missing\n",
                encoding="utf-8-sig",
            )
            self.assertEqual(kb_hub.raw_changes(rec, {"R1": str(raw)}, deep=False),
                             {"added": 0, "changed": 0, "missing": 0, "depth": "top"})
            self.assertEqual(kb_hub.raw_changes(rec, {"R1": str(raw)}, deep=True),
                             {"added": 0, "changed": 0, "missing": 0, "depth": "deep"})

    def test_raw_changes_skips_embedded_packages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            raw, rec = Path(tmp) / "raw", Path(tmp) / "rec"
            (raw / "01_品牌").mkdir(parents=True)
            (raw / "01_品牌" / "intro.docx").write_bytes(b"123")
            emb_dir = raw / "02_初筛包"
            emb_dir.mkdir()
            (emb_dir / "A.pdf").write_bytes(b"abc")
            emb_zip = raw / "02_初筛包_旧.zip"
            emb_zip.write_bytes(b"zip")
            rec.mkdir()
            (rec / "初筛设置.json").write_text(
                json.dumps({"roots": {"R1": str(raw)}, "embedded_packages": [str(emb_dir), str(emb_zip)]}),
                encoding="utf-8",
            )
            (rec / "初筛清单.csv").write_text(
                "根目录,相对位置,字节数,所属压缩包,原因代码\n"
                "R1,01_品牌/intro.docx,3,,default\n",
                encoding="utf-8-sig",
            )
            self.assertEqual(kb_hub.raw_changes(rec, {"R1": str(raw)}, deep=False),
                             {"added": 0, "changed": 0, "missing": 0, "depth": "top"})
            self.assertEqual(kb_hub.raw_changes(rec, {"R1": str(raw)}, deep=True),
                             {"added": 0, "changed": 0, "missing": 0, "depth": "deep"})

    def test_legacy_raw_changes_ignores_thumbs_db_mtime_bump(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / "raw"
            sub = raw / "厂区物料"
            sub.mkdir(parents=True)
            img = sub / "factory.jpg"
            img.write_bytes(b"img")
            old_ts = time.mktime(time.strptime("2026-12-20 10:00", "%Y-%m-%d %H:%M"))
            new_ts = time.mktime(time.strptime("2026-12-25 18:00", "%Y-%m-%d %H:%M"))
            os.utime(img, (old_ts, old_ts))
            thumbs = sub / "Thumbs.db"
            thumbs.write_bytes(b"cache")
            os.utime(thumbs, (new_ts, new_ts))
            os.utime(sub, (new_ts, new_ts))
            # Only Thumbs.db is newer than publish -> no false positive
            self.assertEqual(kb_hub.legacy_raw_changes(raw, "2026-12-22 17:57"),
                             {"added": 0, "changed": 0, "missing": 0, "depth": "top"})
            # A real new file inside sub -> properly flagged
            new_img = sub / "new.jpg"
            new_img.write_bytes(b"new")
            os.utime(new_img, (new_ts, new_ts))
            os.utime(sub, (new_ts, new_ts))
            self.assertEqual(kb_hub.legacy_raw_changes(raw, "2026-12-22 17:57"),
                             {"added": 1, "changed": 0, "missing": 0, "depth": "top"})

    def test_unexported_draft_cus_is_surfaced_even_when_old_pages_handed_off(self) -> None:
        row = {
            **kb_hub.blank_row("箭环", "联网test", ""),
            "id": "P-007", "owner": "杨洋", "status": "已发布·完整版", "mode": "完整版",
            "confirm": "已出页", "confirm_pages": ["箭环-客户确认页.html", "箭环-客户确认页-多版画册补充.html"],
            "cus": 26, "cus_awaiting": 20, "cus_unsent": 6, "cus_draft": 1,
        }
        fu = {"P-007": {"at": "2026-12-23", "to": "杨洋", "note": "在看板标记已通知",
                        "pages": ["箭环-客户确认页.html", "箭环-客户确认页-多版画册补充.html"]}}
        piles = kb_hub.triage([row], r"C:\s", followups=fu)
        self.assertTrue(any("共 25 个问题等客户回复" in c["why"] for c in piles["client"]), piles["client"])
        self.assertTrue(any("另有 1 个新增待问（待汇总）尚未进任何确认页" in c["why"] for c in piles["specialist"]), piles["specialist"])

    def test_confirm_answered_pages_excludes_applied_round1_page(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "P-014_长荣佳知识库"
            fb = vault / kb_hub.FEEDBACK
            st = vault / kb_hub.STATE
            fb.mkdir(parents=True)
            st.mkdir(parents=True)
            p1 = fb / "长荣佳-客户确认页.html"
            p2 = fb / "长荣佳-客户确认页-追问.html"
            p1.write_text('{"revision":"B-20261217-2"}', encoding="utf-8")
            p2.write_text('{"revision":"B-20261228-3"}', encoding="utf-8")
            (st / "applied-feedback.jsonl").write_text(
                json.dumps({"file": "P-014-B-20261217-2-客户确认反馈-20261217-1720.json", "applied_at": "2026-12-17T17:44:44", "sha256": "abc"}, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            rm = kb_hub.confirm_reply_meta(vault)
            done = kb_hub.confirm_answered_pages(vault, ["长荣佳-客户确认页-追问.html", "长荣佳-客户确认页.html"], rm)
            self.assertEqual(done, ["长荣佳-客户确认页.html"])


class ExternalResearchBoardTests(unittest.TestCase):
    def test_external_tasks_turn_stages_into_specialist_work(self) -> None:
        self.assertEqual(kb_hub.external_tasks({}), [])
        self.assertEqual(kb_hub.external_tasks({"stage": "读取失败"}), [])
        tasks = kb_hub.external_tasks({"stage": "可以做·话题库", "ops_latest": "2026-05-13", "ops_files": 1,
                                       "plan_waiting": 3, "to_spot_check": 7, "recheck": 7, "overdue": 0})
        texts = [t for _, t in tasks]
        self.assertTrue(any("enrich-external-knowledge" in t for t in texts))
        self.assertTrue(any("3 题等勾选" in t for t in texts))
        self.assertTrue(any("7 页待抽检" in t for t in texts))
        self.assertTrue(any("按新规则重查" in t for t in texts))

    def test_external_board_reads_a_vault_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "P-001_测试知识库"
            (vault / "01_工作台").mkdir(parents=True)
            record = Path(tmp) / "SEO-Runs/测试/02_初筛记录"
            (record.parent / "03_运营策划/原件/2026-05-13").mkdir(parents=True)
            (record.parent / "03_运营策划/原件/2026-05-13/话题库.xlsx").write_bytes(b"x")
            before = sorted(p.relative_to(tmp).as_posix() for p in Path(tmp).rglob("*"))
            board = kb_hub.external_board(vault, [str(record)])
            self.assertEqual((board["stage"], board["ops_latest"], board["pages"]), ("可以做·话题库", "2026-05-13", 0))
            self.assertEqual(before, sorted(p.relative_to(tmp).as_posix() for p in Path(tmp).rglob("*")))


    def test_pending_review_buckets_match_compile_summary(self) -> None:
        import kb_summary
        import review_cells
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "P-099_甲知识库"
            state = vault / kb_hub.STATE
            (state / "cell-review").mkdir(parents=True)
            docs = [
                {"doc_id": "D1", "item_id": "i1", "tier": "T2", "d_unapproved": True, "d_by": "pending_client"},
                {"doc_id": "D2", "item_id": "i2", "tier": "T2", "d_unapproved": True, "d_by": "internal"},
                {"doc_id": "D3", "item_id": "i3", "tier": "T3", "decision": "D"},
                {"doc_id": "D4", "item_id": "knowledge-points", "tier": "T4"},
                {"doc_id": "D5", "item_id": "i5", "tier": "T2", "role": "reference"},
                {"doc_id": "D6", "item_id": "i6", "tier": "T1"},
            ]
            (state / "docs.jsonl").write_text("\n".join(json.dumps(d) for d in docs), encoding="utf-8")
            (state / "statuses.json").write_text(json.dumps(
                {"D1": "待审", "D2": "待审", "D3": "待审", "D4": "待审", "D5": "参考稿", "D6": "有效"}), encoding="utf-8")
            (state / "routes.json").write_text(json.dumps({"i1": {"reason": "awaiting_client"}}), encoding="utf-8")
            (state / "blocks-raw.jsonl").write_text(json.dumps({"doc_id": "D3", "kind": "row", "cells": {"style": "A-1"}}), encoding="utf-8")
            expected = {"d": 1, "t3": 1, "awaiting_cus": 1, "restricted": 1, "reference": 1, "total": 2}
            self.assertEqual(kb_summary._pending_review_counts(vault), expected)
            self.assertEqual(kb_hub._pending_review_info(vault, {}), expected)
            # An old summary without the new buckets is re-counted, not trusted.
            old = {"pending_review": {"d": 3, "t3": 0, "reference": 1, "total": 4}}
            self.assertEqual(kb_hub._pending_review_info(vault, old), expected)
            # Cells judged + independent read-through: T3 kept out only by the vault's tiers -> restricted.
            (state / "cell-review" / "decisions.jsonl").write_text(
                json.dumps({"cell_key": review_cells.cell_key("A-1"), "decision": "keep"}), encoding="utf-8")
            (state / "cell-review" / "t3-audit.json").write_text(json.dumps({"passed": True, "files_read": 20}), encoding="utf-8")
            expected = {"d": 1, "t3": 0, "awaiting_cus": 1, "restricted": 2, "reference": 1, "total": 1}
            self.assertEqual(kb_summary._pending_review_counts(vault), expected)
            self.assertEqual(kb_hub._pending_review_info(vault, {}), expected)
            self.assertEqual(kb_hub._pending_review_info(vault, {"pending_review": expected}), expected)

    def test_internal_todo_card_lists_buckets_outside_total(self) -> None:
        row = {**kb_hub.blank_row("甲", "一组", ""), "id": "P-021", "status": "已发布·极速版", "mat": 1, "anm": 0,
               "pending_review": {"d": 0, "t3": 3, "awaiting_cus": 60, "restricted": 0, "reference": 0, "total": 3},
               "internal_page_state": "fresh", "internal_page_path": ""}
        card = next(c for c in kb_hub.triage([row], r"C:\s")["specialist"] if c.get("sub") == "internal_todo")
        self.assertIn("待审 3", card["why"])
        self.assertIn("等客户 60", card["why"])
        self.assertNotIn("受限", card["why"])
        self.assertEqual(card["pending_review"], 3)

    def test_mapped_drive_paths_match_unc_records(self) -> None:
        from unittest import mock
        # Q: stands for a mapped share drive; the knowledge base records the UNC path.
        with mock.patch.dict(os.environ, {"EKB_DRIVE_MAPPINGS": json.dumps({"Q:": r"\\srv\share"})}):
            self.assertEqual(kb_hub.unc(r"Q:\原始资料\甲"), r"\\srv\share\原始资料\甲")
            self.assertEqual(kb_hub.norm_path("Q:/原始资料/甲"), kb_hub.norm_path(r"\\srv\share\原始资料\甲"))
            row = {**kb_hub.blank_row("甲知识库", "一组", ""), "id": "P-001", "raw": "",
                   "raw_roots": [r"\\srv\share\原始资料\甲"]}
            unmatched = kb_hub.match_raw([row], [{"path": Path(r"Q:\原始资料\甲"), "group": "未分组"}])
            self.assertEqual(unmatched, [])
            self.assertEqual(row["raw"], r"Q:\原始资料\甲")
            notices: list[str] = []
            cfg = kb_hub.unc_config({"share_root": "Q:\\", "groups": [{"name": "一组", "vault_root": r"Q:\知识库\一组"}],
                                     "raw_roots": [{"path": r"Q:\原始资料"}], "compile_scripts": "C:/x"}, notices)
            self.assertTrue(cfg["share_root"].startswith(r"\\srv\share"))
            self.assertEqual(cfg["groups"][0]["vault_root"], r"\\srv\share\知识库\一组")
            self.assertEqual(cfg["raw_roots"][0]["path"], r"\\srv\share\原始资料")
            self.assertEqual(cfg["compile_scripts"], "C:/x")
            self.assertEqual(len(notices), 1)
            self.assertIn("映射盘符", notices[0])

    def test_unmapped_or_local_paths_are_left_alone(self) -> None:
        from unittest import mock
        with mock.patch("kb_common.canonical_path", side_effect=OSError("offline")), \
                mock.patch("os.path.realpath", side_effect=OSError("offline")):
            self.assertEqual(kb_hub.unc(r"Q:\原始资料"), r"Q:\原始资料")
        with mock.patch("kb_common.canonical_path", side_effect=lambda p: Path(p)):
            self.assertEqual(kb_hub.unc(r"Y:\原始资料"), r"Y:\原始资料")
            notices: list[str] = []
            cfg = kb_hub.unc_config({"share_root": r"Y:\共享"}, notices)
            self.assertEqual(cfg["share_root"], r"Y:\共享")
            self.assertIn("没有映射", notices[0])
        self.assertEqual(kb_hub.unc(r"D:\本地\目录"), r"D:\本地\目录") if os.name != "nt" else None
        self.assertEqual(kb_hub.unc(r"\\srv\share\x"), r"\\srv\share\x")
        self.assertEqual(kb_hub.unc(""), "")

if __name__ == "__main__":
    unittest.main()
