"""AUD-091: concurrent CLI ledger appends stay linear; corrupt tails refuse with a label."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from peacelock.chain import Ledger, lock_path_for
from peacelock.errors import LedgerError

ROOT = Path(__file__).resolve().parent.parent


def _env(ledger: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env["PEACELOCK_LEDGER"] = str(ledger)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _open_args(i: int) -> list[str]:
    return [
        sys.executable, "-m", "peacelock", "open",
        "--mode", "SILENCE", "--channel", "local", "--act-class", "other",
        "--note", f"concurrent {i}",
    ]


def test_concurrent_cli_opens_do_not_fork(tmp_path: Path) -> None:
    ledger = tmp_path / "peacelock_ledger.jsonl"
    procs = [
        subprocess.Popen(_open_args(i), cwd=tmp_path, env=_env(ledger), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for i in range(12)
    ]
    results = [p.communicate(timeout=120) + (p.returncode,) for p in procs]
    for out, err, code in results:
        assert code == 0, (out, err)
    rows = ledger.read_text(encoding="utf-8").splitlines()
    assert len(rows) == 12
    loaded = Ledger.load(ledger)
    result = loaded.verify()
    assert result.ok, result.errors
    assert result.length == 12
    assert lock_path_for(ledger).exists()


def test_stale_in_memory_view_links_to_disk_tip(tmp_path: Path) -> None:
    ledger = tmp_path / "l.jsonl"
    a = Ledger.load(ledger)
    b = Ledger.load(ledger)
    a.open(mode="SILENCE", channel="local", act_class="other")
    rec = b.open(mode="SILENCE", channel="local", act_class="other")
    disk = Ledger.load(ledger)
    assert rec.prev_hash == disk[0].receipt_hash
    assert disk.verify().ok


def test_shrink_and_divergence_refused(tmp_path: Path) -> None:
    ledger = tmp_path / "l.jsonl"
    view = Ledger.load(ledger)
    view.open(mode="SILENCE", channel="local", act_class="other")
    view.open(mode="SILENCE", channel="local", act_class="other")
    original = ledger.read_text(encoding="utf-8")
    first_line = original.splitlines()[0]
    ledger.write_text(first_line + "\n", encoding="utf-8")
    with pytest.raises(LedgerError, match="LEDGER-SHRINK"):
        view.open(mode="SILENCE", channel="local", act_class="other")
    assert ledger.read_text(encoding="utf-8") == first_line + "\n"

    other = tmp_path / "other.jsonl"
    Ledger.load(other).open(mode="SILENCE", channel="local", act_class="other", note="different")
    ledger.write_text(other.read_text(encoding="utf-8") + original.splitlines()[1] + "\n", encoding="utf-8")
    before = ledger.read_text(encoding="utf-8")
    with pytest.raises(LedgerError, match="LEDGER-DIVERGED"):
        view.open(mode="SILENCE", channel="local", act_class="other")
    assert ledger.read_text(encoding="utf-8") == before


def test_truncated_tail_is_labeled_refusal(tmp_path: Path) -> None:
    ledger = tmp_path / "l.jsonl"
    Ledger.load(ledger).open(mode="SILENCE", channel="local", act_class="other")
    text = ledger.read_text(encoding="utf-8")
    ledger.write_text(text + '{"pl_id": "pl_0000', encoding="utf-8")
    with pytest.raises(LedgerError, match="LEDGER-CORRUPT-TAIL"):
        Ledger.load(ledger)
    proc = subprocess.run(
        [sys.executable, "-m", "peacelock", "verify"],
        cwd=tmp_path, env=_env(ledger), capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode != 0
    assert "Traceback" not in proc.stderr
    assert "LEDGER-CORRUPT-TAIL" in (proc.stderr + proc.stdout)
    proc = subprocess.run(_open_args(1), cwd=tmp_path, env=_env(ledger), capture_output=True, text=True, timeout=60)
    assert proc.returncode != 0
    assert "Traceback" not in proc.stderr
    assert ledger.read_text(encoding="utf-8") == text + '{"pl_id": "pl_0000'


def test_corrupt_line_is_labeled_refusal(tmp_path: Path) -> None:
    ledger = tmp_path / "l.jsonl"
    ledger.write_text("not json\n", encoding="utf-8")
    with pytest.raises(LedgerError, match="LEDGER-CORRUPT"):
        Ledger.load(ledger)


# Wave 4A: a JSONL line that parses as JSON but is not an object must fail closed
# with the labeled LEDGER-CORRUPT refusal instead of an AttributeError traceback.
@pytest.mark.parametrize("bad_line", ["[]", '"str"', "123", "null", "true", "[{\"pl_id\": \"x\"}]"])
def test_non_object_line_is_labeled_refusal(tmp_path: Path, bad_line: str) -> None:
    ledger = tmp_path / "l.jsonl"
    ledger.write_text(bad_line + "\n", encoding="utf-8")
    with pytest.raises(LedgerError, match="LEDGER-CORRUPT"):
        Ledger.load(ledger)
    proc = subprocess.run(
        [sys.executable, "-m", "peacelock", "verify"],
        cwd=tmp_path, env=_env(ledger), capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode != 0
    assert "Traceback" not in proc.stderr
    assert "LEDGER-CORRUPT" in (proc.stderr + proc.stdout)
    assert ledger.read_text(encoding="utf-8") == bad_line + "\n"


def test_non_object_line_after_valid_row_refuses_and_keeps_file(tmp_path: Path) -> None:
    ledger = tmp_path / "l.jsonl"
    Ledger.load(ledger).open(mode="SILENCE", channel="local", act_class="other")
    good = ledger.read_text(encoding="utf-8")
    ledger.write_text(good + "[]\n", encoding="utf-8")
    with pytest.raises(LedgerError, match=r"LEDGER-CORRUPT: ledger line 2"):
        Ledger.load(ledger)
    proc = subprocess.run(
        _open_args(1), cwd=tmp_path, env=_env(ledger), capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode != 0
    assert "Traceback" not in proc.stderr
    assert ledger.read_text(encoding="utf-8") == good + "[]\n"
