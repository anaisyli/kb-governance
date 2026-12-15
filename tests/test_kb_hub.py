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
            self.assertIn("更新失败", rows[0]["update_note"])
            self.assertEqual(rows[0]["light"], "red")
            self.assertEqual(rows[1]["status"], "已发布（未纳入扫描）")
            piles = kb_hub.triage(rows, r"C:\s")
            self.assertTrue(any("更新失败" in x["why"] for x in piles["optimizer"]))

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


if __name__ == "__main__":
    unittest.main()
