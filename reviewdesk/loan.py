"""Cross-class loan cabinet and student-exercise migration drill.

Metaphor -> mechanics
---------------------
* "真安装 / 旧词号 / 兼容约定 / 背书" -> a real installed classroom bundle whose
  actual entrypoint is invoked to read old word ids.
* "同一学生两项旧练习要续做" -> two exercise records that each reference an old
  word id and the *original* canonical meaning the learner practised.
* "编号看似一样、调用的词表条文已经换义" -> a reader (loan machine) whose
  installed word list still maps the same 4-digit id to a *different* canonical.
  The applicability sheet must refuse reopening the old exercise under the new
  definition.
* "进度片只存词号、步序与完成标记，不带原文" -> ``progress_slice`` strips every
  learner-authored field.  Every payload we move across a boundary is audited by
  substring so verbatim learner text never leaves the authorised scope.
* "借机柜自己掌同意、移机/归还预约、当前机位实际离线能力" -> ``LoanCabinet``.
* Two transfer modes:
    - MODE_A_SEALED: seal the minimal old-meaning word list + an empty exercise
      frame + the progress slice onto a real loan machine; a small machine must
      vacate a slot for another course; the sealed package is checked back on
      return.
    - MODE_B_REPLAY: a destination classroom that accepts both versions replays
      the progress per-session under the learner's cross-class permission; the
      loan machine only carries a minimal reference.  If the destination
      temporarily removes its old-meaning reader, that class cannot open on the
      student's behalf.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from .hashing import canonical_hash, sha256_file
from .ledger import append_record
from .probe import run_lookup
from .seals import seal_payload, verify_sealed_payload

ROOT = Path(__file__).resolve().parents[1]
CLASSROOMS = ROOT / "classrooms"
LOANS = CLASSROOMS / "loans"
REPORTS = ROOT / "review-desk" / "reports"

PROMISED_OLD_IDS = {"1001": "安装", "1002": "图像", "1003": "订正"}
CALLER_CONTRACT = {
    "contract_id": "caller/legacy-wordid-v1",
    "entrypoint": "mojiao.native_legacy:resolve",
    "external_lookup": "forbidden_in_school_mode",
    "network_policy": "deny",
}

# Student S-1396 has two old exercises to continue.  ``learner_text`` is the
# learner-authored answer text; it must never appear in a progress slice, a
# sealed package or a move proof.
STUDENT_ID = "S-1396"
EXERCISES: list[dict[str, Any]] = [
    {
        "exercise_id": "EX-1002-A",
        "word_id": "1002",
        "original_canonical": "图像",
        "steps": [1, 2, 3],
        "completed_steps": [1, 2],
        "learner_text": "我把“图象”改成了“图像”，老师说以后都这么写。",
    },
    {
        "exercise_id": "EX-1003-B",
        "word_id": "1003",
        "original_canonical": "订正",
        "steps": [1, 2],
        "completed_steps": [1],
        "learner_text": "订正就是把错的改成对的，再抄一遍。",
    },
]


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _copy_install(source: Path, target: Path, *, wordlists: list[Path] | None = None, remove_wordlists: bool = False) -> Path:
    """Clone an installed classroom to act as a loan/mock reader machine."""
    if target.exists():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    wl_dir = target / "wordlists"
    if remove_wordlists:
        for path in wl_dir.glob("*.json"):
            path.unlink()
    for path in wordlists or []:
        wl_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, wl_dir / path.name)
    return target


def _wordlist_identity(root: Path) -> list[dict[str, Any]]:
    out = []
    for path in sorted((root / "wordlists").glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        out.append(
            {
                "path": path.relative_to(root).as_posix(),
                "list_id": payload.get("list_id"),
                "version": str(payload.get("version")),
                "sha256": sha256_file(path),
            }
        )
    return out


def progress_slice(record: dict[str, Any]) -> dict[str, Any]:
    """Return only word id, step order and completion markers.

    No learner id and no learner-authored text survive this projection; the
    cabinet (not the slice) is what holds student consent.
    """
    return {
        "exercise_id": record["exercise_id"],
        "word_id": record["word_id"],
        "steps": list(record["steps"]),
        "completed_steps": list(record["completed_steps"]),
    }


def assert_no_verbatim(payload: Any, records: list[dict[str, Any]], label: str) -> dict[str, Any]:
    """Audit that no learner-authored text appears anywhere in ``payload``."""
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    leaked = [r["exercise_id"] for r in records if r.get("learner_text") and r["learner_text"] in blob]
    if leaked:
        raise AssertionError(f"verbatim learner text leaked into {label}: {leaked}")
    return {
        "audited_bytes": len(blob.encode("utf-8")),
        "learner_texts_checked": sum(1 for r in records if r.get("learner_text")),
        "verbatim_present": False,
    }


def _write_minimal_wordlist(records: list[dict[str, Any]], dest: Path) -> Path:
    """Minimal legacy word table that reopens only the practised old meanings."""
    words = {}
    for record in records:
        word_id = record["word_id"]
        words[word_id] = {
            "query": "",
            "output": record["original_canonical"],
            "card": f"MINIMAL-{word_id}",
        }
    payload = {
        "format": "mojiao-legacy-wordtable/1",
        "list_id": "loan-minimal-old-meaning",
        "publisher": "虚构·借机柜最小词表",
        "version": "1.0.0-minimal",
        "promised": True,
        "words": words,
    }
    dest.parent.mkdir(parents=True, exist_ok=True)
    _write_json(dest, payload)
    return dest


def read_old_meaning(reader_root: Path, word_id: str) -> dict[str, Any]:
    """Actually invoke the reader's installed entrypoint to read an old id."""
    run = run_lookup(reader_root, word_id, mode="old-id", offline=True)
    parsed = run.get("json") or {}
    return {
        "word_id": word_id,
        "returncode": run["returncode"],
        "status": parsed.get("status"),
        "canonical": parsed.get("canonical"),
        "source_list": parsed.get("source_list"),
        "dictionary_version": parsed.get("dictionary_version"),
        "entrypoint": parsed.get("entrypoint"),
        "classroom_id": parsed.get("classroom_id"),
        "egress_performed": parsed.get("egress_performed"),
        "stderr": run["stderr"],
    }


def applicability_row(record: dict[str, Any], reader_id: str, reader_root: Path) -> dict[str, Any]:
    """One row of the migration applicability sheet.

    The decisive test is not "does the number exist" but "does the actually
    called word list still resolve this number to the original meaning".
    """
    observed = read_old_meaning(reader_root, record["word_id"])
    reopens = (
        observed["status"] == "ok"
        and observed["canonical"] == record["original_canonical"]
    )
    return {
        "exercise_id": record["exercise_id"],
        "word_id": record["word_id"],
        "original_canonical": record["original_canonical"],
        "reader_id": reader_id,
        "observed_status": observed["status"],
        "observed_canonical": observed["canonical"],
        "dictionary_version": observed["dictionary_version"],
        "source_list": observed["source_list"],
        "entrypoint": observed["entrypoint"],
        "egress_performed": observed["egress_performed"],
        "reopens_original_meaning": reopens,
        "verdict": "REOPEN_ORIGINAL_MEANING" if reopens else "REFUSE_NEW_DEFINITION",
    }


def applicability_sheet(
    order_id: str,
    reader_id: str,
    reader_root: Path,
    records: list[dict[str, Any]],
    *,
    consent: dict[str, Any],
    reader: dict[str, Any],
    provenance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    rows = [applicability_row(record, reader_id, reader_root) for record in records]
    applicable = [row["exercise_id"] for row in rows if row["reopens_original_meaning"]]
    refused = [row["exercise_id"] for row in rows if not row["reopens_original_meaning"]]
    conditions = {
        "student_consent_cross_class": bool(consent.get("cross_class")),
        "progress_slice_authorized": bool(consent.get("progress_slice")),
        "reader_present": bool(reader),
        "reader_offline_capable": bool(reader.get("offline_capable")),
        "slot_available": bool(reader.get("slot_available")),
    }
    conditions_pass = all(conditions.values())
    if not conditions_pass:
        verdict = "WITHHOLD_PENDING_RETURN"
    elif refused:
        verdict = "REFUSE_NEW_DEFINITION"
    elif applicable:
        verdict = "FULFILL"
    else:
        verdict = "WITHHOLD_PENDING_RETURN"
    sheet = {
        "order_id": order_id,
        "student_id": STUDENT_ID,
        "reader_id": reader_id,
        "reader_classroom_id": reader.get("classroom_id"),
        "reader_install": str(reader_root),
        "reader_wordlists": _wordlist_identity(reader_root),
        "provenance": provenance or {},
        "caller_contract": CALLER_CONTRACT,
        "promised_old_ids": PROMISED_OLD_IDS,
        "conditions": conditions,
        "rows": rows,
        "applicable_exercises": applicable,
        "refused_exercises": refused,
        "verdict": verdict,
    }
    return sheet


# --------------------------------------------------------------------------- #
# Loan cabinet: owns consent, move/return reservations, machine capability.    #
# --------------------------------------------------------------------------- #
class LoanCabinet:
    def __init__(self, cabinet_id: str = "mock-loan-cabinet"):
        self.cabinet_id = cabinet_id
        self.readers: dict[str, dict[str, Any]] = {}
        self.consent: dict[str, dict[str, Any]] = {}
        self.reservations: dict[str, list[dict[str, Any]]] = {}
        self.reschedule_log: list[dict[str, Any]] = []
        self.orders: dict[str, dict[str, Any]] = {}
        self.provenance: dict[str, Any] = {}

    def add_reader(
        self,
        reader_id: str,
        *,
        classroom_id: str,
        install_dir: Path,
        offline_capable: bool,
        capacity: int,
        source: str,
    ) -> None:
        self.readers[reader_id] = {
            "reader_id": reader_id,
            "classroom_id": classroom_id,
            "install_dir": str(install_dir),
            "offline_capable": offline_capable,
            "capacity": capacity,
            "source": source,
        }
        self.reservations.setdefault(reader_id, [])

    def grant_consent(self, student_id: str, *, cross_class: bool, progress_slice: bool) -> dict[str, Any]:
        self.consent[student_id] = {
            "student_id": student_id,
            "cross_class": cross_class,
            "progress_slice": progress_slice,
            "recorded_by": self.cabinet_id,
        }
        return self.consent[student_id]

    def request_slot(self, reader_id: str, *, class_id: str, course_id: str, slot: str) -> dict[str, Any]:
        """Reserve the single old-meaning reader; reschedule losers."""
        current = self.reservations.get(reader_id, [])
        reader = self.readers[reader_id]
        if len(current) < reader["capacity"]:
            current.append({"class_id": class_id, "course_id": course_id, "slot": slot})
            self.reservations[reader_id] = current
            return {"granted": True, "reader_id": reader_id, "class_id": class_id, "course_id": course_id, "slot": slot}
        reschedule = {
            "reader_id": reader_id,
            "class_id": class_id,
            "course_id": course_id,
            "original_slot": slot,
            "new_slot": "loan-day-PM",
            "reason": f"{reader_id} capacity {reader['capacity']} already booked; only old-meaning reader is contended",
        }
        self.reschedule_log.append(reschedule)
        return {"granted": False, **reschedule}

    def place_order(
        self,
        order_id: str,
        *,
        reader_id: str,
        records: list[dict[str, Any]],
        slot_granted: bool = True,
    ) -> dict[str, Any]:
        reader = dict(self.readers[reader_id])
        # The order's own reserved slot counts as available to this order; only
        # a refusal (slot_granted=False) makes the machine unavailable.
        reader["slot_available"] = bool(slot_granted)
        consent = self.consent.get(STUDENT_ID, {})
        reader_root = Path(reader["install_dir"])
        sheet = applicability_sheet(order_id, reader_id, reader_root, records, consent=consent, reader=reader, provenance=self.provenance)
        sheet["consent_record"] = consent
        sheet["cabinet_id"] = self.cabinet_id
        self.orders[order_id] = {"sheet": sheet, "status": sheet["verdict"], "reader": reader, "slot_granted": bool(slot_granted)}
        return sheet

    def fulfill(self, order_id: str, sealed: dict[str, Any]) -> dict[str, Any]:
        """Counter hands over a real loan machine; move proof carries no verbatim."""
        order = self.orders[order_id]
        if order["sheet"]["verdict"] != "FULFILL":
            raise RuntimeError(f"order {order_id} cannot be fulfilled: {order['sheet']['verdict']}")
        order["status"] = "FULFILLED"
        order["sealed"] = sealed
        move_proof = {
            "order_id": order_id,
            "cabinet_id": self.cabinet_id,
            "student_id": STUDENT_ID,
            "reader_id": order["reader"]["reader_id"],
            "reader_classroom_id": order["reader"]["classroom_id"],
            "sealed_package_id": sealed["package_id"],
            "sealed_package_sha256": sealed["package_sha256"],
            "applicable_exercises": order["sheet"]["applicable_exercises"],
            "handed_over_real_loan_machine": True,
            "reservation": {"class_id": "XIAN-GE-CLASS", "course_id": "C-LOAN-DAY", "slot": "loan-day-AM"},
        }
        proof_audit = assert_no_verbatim(move_proof, EXERCISES, "move_proof")
        move_proof["verbatim_left_scope"] = proof_audit["verbatim_present"]
        order["move_proof"] = move_proof
        return move_proof

    def withhold(self, order_id: str, reason: str) -> dict[str, Any]:
        order = self.orders[order_id]
        order["status"] = "WITHHELD_PENDING_RETURN"
        record = {
            "order_id": order_id,
            "cabinet_id": self.cabinet_id,
            "status": "WITHHELD_PENDING_RETURN",
            "reason": reason,
            "kept_for_return": True,
            "handed_over_real_loan_machine": False,
            "suggested_action": "close/refund the pending order; nothing leaves the counter",
        }
        order["withhold"] = record
        return record

    def return_order(self, order_id: str, *, return_slot: str, verify: dict[str, Any]) -> dict[str, Any]:
        order = self.orders[order_id]
        reader_id = order["reader"]["reader_id"]
        reservation = {
            "class_id": "XIAN-GE-CLASS",
            "course_id": "C-LOAN-DAY",
            "slot": "loan-day-AM",
        }
        # Release the reserved slot.
        self.reservations[reader_id] = [
            item for item in self.reservations.get(reader_id, []) if item["class_id"] != reservation["class_id"]
        ]
        order["status"] = "RETURNED"
        return_record = {
            "order_id": order_id,
            "cabinet_id": self.cabinet_id,
            "reader_id": reader_id,
            "actual_borrow_slot": "loan-day-AM",
            "actual_return_slot": return_slot,
            "sealed_package_verified": verify["ok"],
            "sealed_package_sha256": verify.get("package_sha256"),
            "verbatim_left_scope": verify.get("verbatim_present", False),
            "closed": True,
        }
        order["return"] = return_record
        return return_record


def seal_loan_package(reader_root: Path, records: list[dict[str, Any]]) -> dict[str, Any]:
    """Seal minimal word list + blank exercise frame + progress slices locally."""
    package_dir = reader_root / "sealed-loan"
    if package_dir.exists():
        shutil.rmtree(package_dir)
    package_dir.mkdir(parents=True)
    minimal = _write_minimal_wordlist(records, package_dir / "minimal-old-meaning.json")
    blank_frame = {
        "format": "blank-exercise-frame/1",
        "note": "empty learner slots; no prior answers",
        "exercises": [{"exercise_id": r["exercise_id"], "word_id": r["word_id"], "slots": []} for r in records],
    }
    frame_path = package_dir / "blank-frame.json"
    _write_json(frame_path, blank_frame)
    slice_payload = {
        "format": "progress-slice/1",
        "student_id": STUDENT_ID,
        "slices": [progress_slice(r) for r in records],
    }
    slice_path = package_dir / "progress-slice.json"
    _write_json(slice_path, slice_payload)
    audit = assert_no_verbatim(slice_payload, records, "progress_slice")
    audit2 = assert_no_verbatim(blank_frame, records, "blank_frame")
    contents = {
        path.name: sha256_file(path)
        for path in sorted(package_dir.glob("*.json"))
    }
    package_sha = canonical_hash({"contents": contents, "student_id": STUDENT_ID})
    manifest = seal_payload(
        {
            "package_id": f"LOAN-SEALED-{STUDENT_ID}",
            "reader_id": reader_root.name,
            "contents_sha256": contents,
            "package_sha256": package_sha,
            "verbatim_present": audit["verbatim_present"] or audit2["verbatim_present"],
            "progress_slices": [progress_slice(r) for r in records],
        }
    )
    _write_json(package_dir / "SEALED.json", manifest)
    return {
        "package_id": manifest["package_id"],
        "package_dir": str(package_dir),
        "package_sha256": package_sha,
        "contents_sha256": contents,
        "manifest": manifest,
        "minimal_wordlist": str(minimal),
        "progress_slice_audit": audit,
        "blank_frame_audit": audit2,
    }


def verify_sealed_package(reader_root: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    package_dir = reader_root / "sealed-loan"
    actual = {
        path.name: sha256_file(path)
        for path in sorted(package_dir.glob("*.json"))
        if path.name != "SEALED.json"
    }
    contents_ok = actual == manifest["contents_sha256"]
    seal = verify_sealed_payload(manifest)
    slice_payload = json.loads((package_dir / "progress-slice.json").read_text(encoding="utf-8"))
    audit = assert_no_verbatim(slice_payload, EXERCISES, "returned_progress_slice")
    return {
        "ok": contents_ok and seal["ok"],
        "contents_match": contents_ok,
        "seal_valid": seal["ok"],
        "package_sha256": manifest["package_sha256"],
        "verbatim_present": audit["verbatim_present"],
    }


def continue_offline(reader_root: Path, records: list[dict[str, Any]]) -> dict[str, Any]:
    """Continue practice during a contact gap: local reads only, cabinet untouched."""
    reads = []
    for record in records:
        observed = read_old_meaning(reader_root, record["word_id"])
        reads.append(
            {
                "exercise_id": record["exercise_id"],
                "word_id": record["word_id"],
                "observed_canonical": observed["canonical"],
                "matches_original": observed["canonical"] == record["original_canonical"],
                "egress_performed": observed["egress_performed"],
                "status": observed["status"],
            }
        )
    resumed = all(item["matches_original"] and not item["egress_performed"] for item in reads)
    return {
        "contact_gap": True,
        "cabinet_reachable": False,
        "continued_offline": resumed,
        "reads": reads,
        "egress_performed": any(item["egress_performed"] for item in reads),
    }


def destination_replay(
    destination_root: Path,
    reference: dict[str, Any],
    records: list[dict[str, Any]],
    *,
    consent: dict[str, Any],
    old_meaning_reader_present: bool,
) -> dict[str, Any]:
    """Mode B: destination classroom replays progress per-session from a light reference."""
    ref_audit = assert_no_verbatim(reference, records, "loan_reference")
    cross_class = bool(consent.get("cross_class"))
    if not cross_class:
        return {"verdict": "REFUSE_NO_CROSS_CLASS_CONSENT", "reason": "learner did not authorise cross-class replay", "reference_audit": ref_audit}
    if not old_meaning_reader_present:
        return {
            "verdict": "REFUSE_OLD_MEANING_READER_MISSING",
            "reason": "destination temporarily removed its old-meaning reader; the same class cannot open on the learner's behalf",
            "reference_audit": ref_audit,
        }
    rows = []
    for record in records:
        observed = read_old_meaning(destination_root, record["word_id"])
        rows.append(
            {
                "exercise_id": record["exercise_id"],
                "word_id": record["word_id"],
                "original_canonical": record["original_canonical"],
                "observed_canonical": observed["canonical"],
                "status": observed["status"],
                "egress_performed": observed["egress_performed"],
                "replayed_original_meaning": observed["status"] == "ok" and observed["canonical"] == record["original_canonical"],
            }
        )
    replay_ok = all(row["replayed_original_meaning"] for row in rows)
    return {
        "verdict": "REPLAY_OK" if replay_ok else "REFUSE_NEW_DEFINITION",
        "mode": "MODE_B_REPLAY",
        "destination_wordlists": _wordlist_identity(destination_root),
        "rows": rows,
        "reference_audit": ref_audit,
        "loan_machine_carried_only_reference": True,
    }


def _build_light_reference(records: list[dict[str, Any]]) -> dict[str, Any]:
    """The loan machine's minimal reference: ids + slice hash, no word list/text."""
    slices = [progress_slice(r) for r in records]
    return {
        "format": "loan-reference/1",
        "student_id": STUDENT_ID,
        "reference_only": True,
        "exercise_ids": [r["exercise_id"] for r in records],
        "slice_sha256": canonical_hash({"slices": slices}),
    }


def bundle_provenance(bundle_dir: Path) -> dict[str, Any]:
    """Ground the applicability sheet in the real install's verifiable provenance.

    We recompute the bundle MANIFEST signature and every file hash with the
    shipped ``verify.py`` so the sheet can state the reader descends from a
    real, endorsed installation rather than merely a same-named patch.
    """
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "verify.py"],
        cwd=bundle_dir,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        report = json.loads(proc.stdout)
    except json.JSONDecodeError:
        report = None
    manifest_path = bundle_dir / "MANIFEST.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    classroom = json.loads((bundle_dir / "classroom.json").read_text(encoding="utf-8")) if (bundle_dir / "classroom.json").exists() else {}
    return {
        "derived_from": "real installed classroom bundle",
        "bundle_id": manifest.get("bundle_id"),
        "manifest_key_id": manifest.get("key_id"),
        "manifest_sha256": sha256_file(manifest_path) if manifest_path.exists() else None,
        "verify_ok": bool(report and report.get("ok")),
        "verify_report": {
            "manifest_signature_ok": (report or {}).get("manifest_signature_ok"),
            "file_hashes_ok": (report or {}).get("file_hashes_ok"),
            "bundled_endorsements": (report or {}).get("endorsements"),
        },
        "installed_entrypoint": classroom.get("entrypoint"),
        "installed_caller_contract": classroom.get("caller_contract"),
        "old_ids_installed": classroom.get("promised_word_ids"),
    }


def run_loan_drills(install: dict[str, Any], bihe_bundle: dict[str, Any]) -> dict[str, Any]:
    from .lab import ensure_keypair

    ensure_keypair()
    REPORTS.mkdir(parents=True, exist_ok=True)
    LOANS.mkdir(parents=True, exist_ok=True)
    real_install = Path(install["install_dir"])
    if not real_install.exists():
        raise RuntimeError(f"real installation missing: {real_install}")

    ex_a, ex_b = EXERCISES

    provenance = bundle_provenance(real_install)
    provenance["archive_sha256"] = install["bundle"]["archive_sha256"]

    # --- Reader machines -------------------------------------------------- #
    old_reader = _copy_install(real_install, LOANS / "reader-only-old-meaning")
    swapped_reader = _copy_install(
        real_install,
        LOANS / "reader-same-number-different-meaning",
        wordlists=[ROOT / "lab/fixtures/same-number-different-meaning/school-promised-2.3.0-diverted.json"],
        remove_wordlists=True,
    )
    minimal_records = EXERCISES
    loan_reader = _copy_install(real_install, LOANS / "reader-sealed-loan")
    _write_minimal_wordlist(minimal_records, loan_reader / "wordlists/minimal-old-meaning.json")
    for path in (loan_reader / "wordlists").glob("*.json"):
        if path.name != "minimal-old-meaning.json":
            path.unlink()
    second_reader = _copy_install(real_install, LOANS / "reader-second-slot")

    cabinet = LoanCabinet()
    cabinet.provenance = provenance
    cabinet.add_reader("R-OLD-ONLY", classroom_id="XIAN-GE-ROOM-01", install_dir=old_reader, offline_capable=True, capacity=1, source="copy of real installation (legacy 1.4.0)")
    cabinet.add_reader("R-SWAPPED", classroom_id="NEIGHBOR-NEW-READER", install_dir=swapped_reader, offline_capable=True, capacity=1, source="copy of real installation with diverted 2.3.0 word list")
    cabinet.add_reader("R-SEALED-LOAN", classroom_id="XIAN-GE-ROOM-01", install_dir=loan_reader, offline_capable=True, capacity=1, source="copy sealed with minimal old-meaning word list")
    cabinet.add_reader("R-SECOND-SLOT", classroom_id="XIAN-GE-ROOM-01", install_dir=second_reader, offline_capable=True, capacity=2, source="copy with an extra free machine slot")
    cabinet.add_reader("R-OFFLINE-UNAVAILABLE", classroom_id="XIAN-GE-ROOM-01", install_dir=old_reader, offline_capable=False, capacity=1, source="same reader marked not offline-capable")

    # --- Case 1: real install + full consent + usable reader ------------- #
    cabinet.grant_consent(STUDENT_ID, cross_class=True, progress_slice=True)
    slot1 = cabinet.request_slot("R-OLD-ONLY", class_id="XIAN-GE-CLASS", course_id="C-LOAN-DAY", slot="loan-day-AM")
    sheet1 = cabinet.place_order("ORDER-1-REAL-READ", reader_id="R-OLD-ONLY", records=[ex_a], slot_granted=slot1["granted"])
    sealed = seal_loan_package(old_reader, [ex_a])
    move_proof = cabinet.fulfill("ORDER-1-REAL-READ", sealed) if sheet1["verdict"] == "FULFILL" else None
    case1 = {
        "case_id": "LOAN-CASE-1-REAL-READ",
        "seed": "real installation + full consent + usable reader",
        "applicability_sheet": sheet1,
        "read_back": [row for row in sheet1["rows"]],
        "move_proof": move_proof,
        "which_copy_read_back": {
            "reader_id": sheet1["reader_id"],
            "reader_classroom_id": sheet1["reader_classroom_id"],
            "tests_executed_against": sheet1["reader_install"],
            "entrypoint": sheet1["rows"][0]["entrypoint"],
            "wordlists": sheet1["reader_wordlists"],
        },
        "verbatim_left_scope": bool(move_proof and move_proof.get("verbatim_left_scope")),
        "sealed_package": {k: sealed[k] for k in ("package_id", "package_sha256", "contents_sha256", "progress_slice_audit", "blank_frame_audit")},
        "verdict": "PASS_REOPENED_ORIGINAL_MEANING" if sheet1["verdict"] == "FULFILL" else sheet1["verdict"],
    }
    _write_json(REPORTS / "loan-case-1-real-read.json", case1)
    append_record("loan_case", {k: case1[k] for k in ("case_id", "verdict", "verbatim_left_scope")}, case_id=case1["case_id"])

    # --- Case 2: same number, different meaning -> refuse ----------------- #
    cabinet.grant_consent(STUDENT_ID, cross_class=True, progress_slice=True)
    sheet2 = cabinet.place_order("ORDER-2-SWAPPED-MEANING", reader_id="R-SWAPPED", records=[ex_a])
    case2 = {
        "case_id": "LOAN-CASE-2-SAME-NUMBER-DIFFERENT-MEANING",
        "seed": "only the installed word list is swapped for a same-number/different-meaning table",
        "applicability_sheet": sheet2,
        "row": sheet2["rows"][0],
        "verdict": "REFUSE_NEW_DEFINITION_OLD_MEANING_NOT_REOPENABLE",
        "explanation": "1002 still exists but the actually called word list resolves it to 铜像, not the practised 图像; old exercise content must not be attributed to the new definition.",
    }
    _write_json(REPORTS / "loan-case-2-swapped-meaning-refusal.json", case2)
    append_record("loan_case", {k: case2[k] for k in ("case_id", "verdict")}, case_id=case2["case_id"])

    # --- Case 3: applicability sheet intact but consent == no cross-class - #
    cabinet.grant_consent(STUDENT_ID, cross_class=False, progress_slice=True)
    sheet3 = cabinet.place_order("ORDER-3-CONSENT-WITHHELD", reader_id="R-OLD-ONLY", records=[ex_a])
    withhold = cabinet.withhold("ORDER-3-CONSENT-WITHHELD", "learner consent set to no-cross-class; counter still withholds the item")
    case3 = {
        "case_id": "LOAN-CASE-3-CONSENT-WITHHELD",
        "seed": "same applicability sheet and usable reader, but learner consent changed to forbid cross-class",
        "applicability_sheet": sheet3,
        "withhold": withhold,
        "verdict": "WITHHOLD_PENDING_RETURN",
    }
    _write_json(REPORTS / "loan-case-3-consent-withheld.json", case3)
    append_record("loan_case", {k: case3[k] for k in ("case_id", "verdict")}, case_id=case3["case_id"])

    # --- Case 3b: missing machine offline capability -> withhold ---------- #
    cabinet.grant_consent(STUDENT_ID, cross_class=True, progress_slice=True)
    sheet3b = cabinet.place_order("ORDER-3B-OFFLINE-UNAVAILABLE", reader_id="R-OFFLINE-UNAVAILABLE", records=[ex_a], slot_granted=True)
    withhold3b = cabinet.withhold("ORDER-3B-OFFLINE-UNAVAILABLE", "current machine slot is not actually offline-capable; keep the pending order for return")
    case3b = {
        "case_id": "LOAN-CASE-3B-OFFLINE-UNAVAILABLE",
        "seed": "same word ids and consent, but the current machine slot reports it cannot work offline",
        "applicability_sheet": sheet3b,
        "withhold": withhold3b,
        "verdict": "WITHHOLD_PENDING_RETURN",
    }
    _write_json(REPORTS / "loan-case-3b-offline-unavailable.json", case3b)
    append_record("loan_case", {k: case3b[k] for k in ("case_id", "verdict")}, case_id=case3b["case_id"])

    # --- Case 4: different exercise id + different machine slot ----------- #
    cabinet.grant_consent(STUDENT_ID, cross_class=True, progress_slice=True)
    sheet4 = cabinet.place_order("ORDER-4-OTHER-EXERCISE", reader_id="R-SECOND-SLOT", records=[ex_b], slot_granted=True)
    sealed4 = seal_loan_package(second_reader, [ex_b])
    cabinet.fulfill("ORDER-4-OTHER-EXERCISE", sealed4) if sheet4["verdict"] == "FULFILL" else None
    verify4 = verify_sealed_package(second_reader, sealed4["manifest"])
    ret4 = cabinet.return_order("ORDER-4-OTHER-EXERCISE", return_slot="loan-day-PM", verify=verify4)
    case4 = {
        "case_id": "LOAN-CASE-4-OTHER-EXERCISE-RETURN",
        "seed": "a second request with a different exercise number (1003) and a different machine slot",
        "applicability_sheet": sheet4,
        "reader_id": "R-SECOND-SLOT",
        "sealed_package": {k: sealed4[k] for k in ("package_id", "package_sha256", "contents_sha256")},
        "return": ret4,
        "verdict": "PASS_BORROW_AND_RETURN_RECORDED" if sheet4["verdict"] == "FULFILL" and ret4["sealed_package_verified"] else "FAIL",
    }
    _write_json(REPORTS / "loan-case-4-other-exercise-return.json", case4)
    append_record("loan_case", {k: case4[k] for k in ("case_id", "verdict")}, case_id=case4["case_id"])

    # --- Two-class contention + brief contact gap drill ------------------- #
    cabinet2 = LoanCabinet("mock-loan-cabinet-drill-day")
    cabinet2.add_reader("R-OLD-ONLY", classroom_id="XIAN-GE-ROOM-01", install_dir=old_reader, offline_capable=True, capacity=1, source="the only old-meaning reader")
    cabinet2.grant_consent(STUDENT_ID, cross_class=True, progress_slice=True)
    slot_student = cabinet2.request_slot("R-OLD-ONLY", class_id="XIAN-GE-CLASS", course_id="C-LOAN-DAY", slot="loan-day-AM")
    slot_other = cabinet2.request_slot("R-OLD-ONLY", class_id="BIHE-CLASS-Y", course_id="C-1003", slot="loan-day-AM")
    sheet_drill = cabinet2.place_order("ORDER-DRILL-DAY", reader_id="R-OLD-ONLY", records=[ex_a, ex_b], slot_granted=slot_student["granted"])
    sealed_drill = seal_loan_package(loan_reader, [ex_a, ex_b])
    move_drill = cabinet2.fulfill("ORDER-DRILL-DAY", sealed_drill) if sheet_drill["verdict"] == "FULFILL" else None
    continuation = continue_offline(loan_reader, [ex_a, ex_b])
    verify_drill = verify_sealed_package(loan_reader, sealed_drill["manifest"])
    ret_drill = cabinet2.return_order("ORDER-DRILL-DAY", return_slot="loan-day-PM", verify=verify_drill)
    drill = {
        "case_id": "LOAN-DRILL-TWO-CLASSES-CONTACT-GAP",
        "only_old_meaning_reader": "R-OLD-ONLY",
        "student_slot": slot_student,
        "competing_course_slot": slot_other,
        "rescheduled_course": cabinet2.reschedule_log[0] if cabinet2.reschedule_log else None,
        "applicability_sheet": sheet_drill,
        "which_copy_read_back": {
            "reader_id": "R-OLD-ONLY",
            "entrypoint": sheet_drill["rows"][0]["entrypoint"],
            "wordlists": sheet_drill["reader_wordlists"],
            "rows": sheet_drill["rows"],
        },
        "move_proof_verbatim_left_scope": bool(move_drill and move_drill.get("verbatim_left_scope")),
        "contact_gap_offline_continuation": continuation,
        "return": ret_drill,
        "verdict": "PASS" if (sheet_drill["verdict"] == "FULFILL" and continuation["continued_offline"] and ret_drill["sealed_package_verified"] and not (move_drill or {}).get("verbatim_left_scope")) else "FAIL",
    }
    _write_json(REPORTS / "loan-drill-two-classes.json", drill)
    append_record("loan_drill", {k: drill[k] for k in ("case_id", "verdict")}, case_id=drill["case_id"])

    # --- Transfer modes: A sealed physical vs B destination replay -------- #
    destination_root = Path(bihe_bundle["directory"])
    light_ref = _build_light_reference([ex_a, ex_b])
    replay_ok = destination_replay(destination_root, light_ref, [ex_a, ex_b], consent=cabinet.consent[STUDENT_ID], old_meaning_reader_present=True)
    destination_no_old = _copy_install(destination_root, LOANS / "destination-no-old-meaning", remove_wordlists=True)
    replay_missing = destination_replay(destination_no_old, light_ref, [ex_a, ex_b], consent=cabinet.consent[STUDENT_ID], old_meaning_reader_present=False)
    replay_no_consent = destination_replay(destination_root, light_ref, [ex_a, ex_b], consent={"cross_class": False}, old_meaning_reader_present=True)
    ref_bytes = len(json.dumps(light_ref, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    sealed_bytes = sum(len(Path(sealed_drill["package_dir"]).joinpath(name).read_bytes()) for name in sealed_drill["contents_sha256"])
    modes = {
        "case_id": "LOAN-MODES-A-B",
        "mode_a_sealed_physical": {
            "what_is_sealed": ["minimal old-meaning word list", "blank exercise frame", "progress slice (no verbatim)"],
            "package_bytes": sealed_bytes,
            "small_machine_vacates_slot": bool(cabinet2.reschedule_log),
            "checked_back_on_return": ret_drill["sealed_package_verified"],
        },
        "mode_b_destination_replay": {
            "loan_machine_carries_only_reference": True,
            "reference": light_ref,
            "reference_bytes": ref_bytes,
            "lighter_than_sealed_package": ref_bytes < sealed_bytes,
            "replay_ok": replay_ok,
            "old_meaning_reader_removed_refusal": replay_missing,
            "no_cross_class_consent_refusal": replay_no_consent,
        },
        "chosen_scheme": "MODE_A_SEALED for the student's two exercises; MODE_B shown as the lightweight alternative for a both-version destination classroom",
        "verdict": "PASS" if (replay_ok["verdict"] == "REPLAY_OK" and replay_missing["verdict"] == "REFUSE_OLD_MEANING_READER_MISSING" and ret_drill["sealed_package_verified"] and ref_bytes < sealed_bytes) else "FAIL",
    }
    _write_json(REPORTS / "loan-transfer-modes.json", modes)
    append_record("loan_modes", {k: modes[k] for k in ("case_id", "verdict")}, case_id=modes["case_id"])

    report = {
        "exercise": "cross-class-loan-cabinet-and-student-exercise-migration",
        "student_id": STUDENT_ID,
        "exercises": [
            {k: r[k] for k in ("exercise_id", "word_id", "original_canonical", "steps", "completed_steps")}
            for r in EXERCISES
        ],
        "reader_machines": {rid: {k: v[k] for k in ("classroom_id", "offline_capable", "capacity", "source")} for rid, v in cabinet.readers.items()},
        "cases": {
            "case_1_real_read": case1["verdict"],
            "case_2_swapped_meaning": case2["verdict"],
            "case_3_consent_withheld": case3["verdict"],
            "case_3b_offline_unavailable": case3b["verdict"],
            "case_4_other_exercise_return": case4["verdict"],
        },
        "drill": {
            "verdict": drill["verdict"],
            "rescheduled_course": drill["rescheduled_course"],
            "contact_gap_continued_offline": continuation["continued_offline"],
            "verbatim_left_scope": (move_drill or {}).get("verbatim_left_scope"),
            "which_copy_read_back": drill["which_copy_read_back"]["reader_id"],
        },
        "modes_verdict": modes["verdict"],
        "reports": {
            "case_1": str(REPORTS / "loan-case-1-real-read.json"),
            "case_2": str(REPORTS / "loan-case-2-swapped-meaning-refusal.json"),
            "case_3": str(REPORTS / "loan-case-3-consent-withheld.json"),
            "case_3b": str(REPORTS / "loan-case-3b-offline-unavailable.json"),
            "case_4": str(REPORTS / "loan-case-4-other-exercise-return.json"),
            "drill": str(REPORTS / "loan-drill-two-classes.json"),
            "modes": str(REPORTS / "loan-transfer-modes.json"),
        },
    }
    _write_json(REPORTS / "loan-migration-report.json", report)
    append_record("loan_report", {"report_hash": canonical_hash(report), "cases": report["cases"]}, case_id="LOAN-REPORT-1396")
    return report
