from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from reviewdesk.loan import (
    EXERCISES,
    STUDENT_ID,
    LoanCabinet,
    assert_no_verbatim,
    continue_offline,
    progress_slice,
    read_old_meaning,
    seal_loan_package,
    verify_sealed_package,
)

ROOT = Path(__file__).resolve().parents[1]


def _make_reader(tmp: Path, wordlist_payload: dict) -> Path:
    """Minimal offline reader: copy the shippable mojiao runtime + one word list."""
    import shutil

    reader = tmp / "reader"
    reader.mkdir()
    shutil.copytree(ROOT / "mojiao", reader / "mojiao", ignore=shutil.ignore_patterns("__pycache__"))
    # The real classroom entrypoint is the Qianzi branch's native legacy resolver.
    shutil.copy2(ROOT / "lab/overlays/qianzi/mojiao/native_legacy.py", reader / "mojiao/native_legacy.py")
    (reader / "contracts").mkdir()
    shutil.copy2(ROOT / "contracts/caller-legacy-wordid-v1.json", reader / "contracts")
    (reader / "wordlists").mkdir()
    (reader / "wordlists/list.json").write_text(json.dumps(wordlist_payload, ensure_ascii=False), encoding="utf-8")
    (reader / "classroom.json").write_text(
        json.dumps(
            {
                "classroom_id": "TEST-ROOM",
                "entrypoint": "mojiao.native_legacy:resolve",
                "wordlists": ["wordlists/list.json"],
                "network_policy": "deny",
            }
        ),
        encoding="utf-8",
    )
    return reader


def _legacy(words: dict[str, str]) -> dict:
    return {
        "format": "mojiao-legacy-wordtable/1",
        "list_id": "test-list",
        "version": "1.0.0",
        "words": {wid: {"query": "", "output": meaning} for wid, meaning in words.items()},
    }


class ProgressSliceTests(unittest.TestCase):
    def test_slice_carries_only_ids_steps_and_markers(self) -> None:
        record = EXERCISES[0]
        sliced = progress_slice(record)
        self.assertEqual(set(sliced.keys()), {"exercise_id", "word_id", "steps", "completed_steps"})
        blob = json.dumps(sliced, ensure_ascii=False)
        self.assertNotIn(record["learner_text"], blob)
        self.assertNotIn(STUDENT_ID, blob)

    def test_verbatim_audit_detects_leak(self) -> None:
        with self.assertRaises(AssertionError):
            assert_no_verbatim({"leak": EXERCISES[0]["learner_text"]}, EXERCISES, "bad")
        audit = assert_no_verbatim(progress_slice(EXERCISES[0]), EXERCISES, "good")
        self.assertFalse(audit["verbatim_present"])


class ApplicabilityTests(unittest.TestCase):
    def test_original_meaning_reopens(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            reader = _make_reader(Path(tmp), _legacy({"1002": "图像"}))
            observed = read_old_meaning(reader, "1002")
            self.assertEqual(observed["status"], "ok")
            self.assertEqual(observed["canonical"], "图像")

    def test_same_number_different_meaning_refuses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            reader = _make_reader(Path(tmp), _legacy({"1002": "铜像"}))
            cabinet = LoanCabinet()
            cabinet.add_reader("R", classroom_id="TEST-ROOM", install_dir=reader, offline_capable=True, capacity=1, source="t")
            cabinet.grant_consent(STUDENT_ID, cross_class=True, progress_slice=True)
            sheet = cabinet.place_order("O", reader_id="R", records=[EXERCISES[0]], slot_granted=True)
            self.assertEqual(sheet["verdict"], "REFUSE_NEW_DEFINITION")
            self.assertFalse(sheet["rows"][0]["reopens_original_meaning"])


class WithholdTests(unittest.TestCase):
    def test_no_cross_class_consent_withholds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            reader = _make_reader(Path(tmp), _legacy({"1002": "图像"}))
            cabinet = LoanCabinet()
            cabinet.add_reader("R", classroom_id="TEST-ROOM", install_dir=reader, offline_capable=True, capacity=1, source="t")
            cabinet.grant_consent(STUDENT_ID, cross_class=False, progress_slice=True)
            sheet = cabinet.place_order("O", reader_id="R", records=[EXERCISES[0]], slot_granted=True)
            self.assertEqual(sheet["verdict"], "WITHHOLD_PENDING_RETURN")
            withhold = cabinet.withhold("O", "no consent")
            self.assertFalse(withhold["handed_over_real_loan_machine"])

    def test_not_offline_capable_withholds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            reader = _make_reader(Path(tmp), _legacy({"1002": "图像"}))
            cabinet = LoanCabinet()
            cabinet.add_reader("R", classroom_id="TEST-ROOM", install_dir=reader, offline_capable=False, capacity=1, source="t")
            cabinet.grant_consent(STUDENT_ID, cross_class=True, progress_slice=True)
            sheet = cabinet.place_order("O", reader_id="R", records=[EXERCISES[0]], slot_granted=True)
            self.assertEqual(sheet["verdict"], "WITHHOLD_PENDING_RETURN")


class SealedPackageTests(unittest.TestCase):
    def test_sealed_package_reopens_and_has_no_verbatim(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            reader = _make_reader(Path(tmp), _legacy({"1002": "图像", "1003": "订正"}))
            sealed = seal_loan_package(reader, [EXERCISES[0], EXERCISES[1]])
            self.assertFalse(sealed["progress_slice_audit"]["verbatim_present"])
            verify = verify_sealed_package(reader, sealed["manifest"])
            self.assertTrue(verify["ok"], verify)
            continuation = continue_offline(reader, [EXERCISES[0], EXERCISES[1]])
            self.assertTrue(continuation["continued_offline"])
            self.assertFalse(continuation["egress_performed"])


if __name__ == "__main__":
    unittest.main()
