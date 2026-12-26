from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest
from PIL import Image

from src.core import converter_batch_jobs as jobs_module
from src.core.converter_batch_jobs import BatchJobBusy, BatchJobError, ConverterBatchJournal
from src.core.atomic_output import staged_output_path
from src.core.worker import ConverterWorker


def _write(path: Path, content: bytes) -> str:
    path.write_bytes(content)
    return hashlib.sha256(content).hexdigest()


def _job(journal: ConverterBatchJournal, source: Path, **config):
    payload = {
        "files": [str(source)],
        "target_format": "PNG",
        "target_ext": ".png",
        "output_dir": str(source.parent / "out"),
        "input_root": None,
        "quality": 90,
        "resize": None,
        "keep_metadata": False,
        "dds_variant": "auto",
        "dds_array_layer": None,
        "tim_palette_index": None,
        "suffix": "",
        "source_aliases": {},
        "recipe": None,
        "collision_policy": "overwrite",
        "recipes_by_source": None,
        **config,
    }
    return journal.create(payload, payload["files"], payload.get("source_aliases"))


def test_input_snapshots_include_aliases_and_recipe_alpha_references(tmp_path):
    source = tmp_path / "source.png"
    alias = tmp_path / "logical.png"
    reference = tmp_path / "alpha.png"
    _write(source, b"source")
    _write(alias, b"alias")
    _write(reference, b"alpha")
    journal = ConverterBatchJournal(tmp_path / "jobs")
    config = {
        "recipe": {
            "steps": [
                {"operation": "alpha_transfer", "reference_path": str(reference)}
            ]
        }
    }
    job_id = _job(journal, source, **config, source_aliases={str(source): str(alias)})
    record = journal.get(job_id)
    assert set(record["fingerprints"]) == {
        str(source), str(alias), str(reference)
    }

    _write(reference, b"edited reference")
    with pytest.raises(BatchJobError, match="changed"):
        journal.verify_input_paths(job_id, [str(reference)])


def test_persisted_gif_frame_tracks_frame_cache_and_original_gif(tmp_path):
    source = tmp_path / "animated.gif"
    frame = tmp_path / "jobs" / "selected_frames" / "frame.png"
    logical_frame = tmp_path / "frame_0001.png"
    _write(source, b"original gif")
    frame.parent.mkdir(parents=True)
    _write(frame, b"composited selected frame")
    journal = ConverterBatchJournal(tmp_path / "jobs")
    job_id = _job(
        journal, frame,
        source_aliases={str(frame): str(logical_frame)},
        frame_sources={str(frame): str(source)},
    )

    record = journal.get(job_id)
    assert set(record["fingerprints"]) == {str(frame), str(source)}
    journal.verify_input_paths(job_id, [str(frame), str(source)])
    _write(source, b"edited gif")
    with pytest.raises(BatchJobError, match="changed"):
        journal.verify_input_paths(job_id, [str(frame), str(source)])


def test_missing_temporary_source_cannot_be_resumed(tmp_path):
    temporary_frame = tmp_path / "frame.png"
    _write(temporary_frame, b"extracted frame")
    journal = ConverterBatchJournal(tmp_path / "jobs")
    job_id = _job(journal, temporary_frame)
    temporary_frame.unlink()

    with pytest.raises(BatchJobError, match="missing"):
        journal.verify_input_paths(job_id, [str(temporary_frame)])


def test_completed_output_external_edit_fails_closed(tmp_path):
    source = tmp_path / "source.png"
    output = tmp_path / "output.png"
    _write(source, b"source")
    journal = ConverterBatchJournal(tmp_path / "jobs")
    job_id = _job(journal, source)
    journal.reserve_destination(job_id, 0, str(output))
    _write(output, b"output")
    journal._update_entry(job_id, 0, status="completed", output_digest=jobs_module._digest_file(output))

    _write(output, b"external edit")
    with pytest.raises(BatchJobError, match="changed or removed"):
        journal.reconcile(job_id, 0)


def test_publication_intent_recovers_only_expected_or_prepublication_bytes(tmp_path):
    source = tmp_path / "source.png"
    output = tmp_path / "output.png"
    _write(source, b"source")
    journal = ConverterBatchJournal(tmp_path / "jobs")
    job_id = _job(journal, source)
    journal.reserve_destination(job_id, 0, str(output))
    expected = _write(output, b"published bytes")
    journal._update_entry(
        job_id, 0, status="publishing", pending_output_digest=expected,
        previous_output_digest=None,
    )
    assert journal.reconcile(job_id, 0) == "completed"
    assert journal.entry(job_id, 0)["output_digest"] == expected

    second = _job(journal, source, suffix="_2")
    second_output = tmp_path / "second.png"
    journal.reserve_destination(second, 0, str(second_output))
    journal._update_entry(
        second, 0, status="publishing", pending_output_digest="a" * 64,
        previous_output_digest=None,
    )
    _write(second_output, b"unexpected")
    with pytest.raises(BatchJobError, match="ambiguous"):
        journal.reconcile(second, 0)


def test_prepublication_crash_retries_only_if_old_destination_is_unchanged(tmp_path):
    source = tmp_path / "source.png"
    destination = tmp_path / "destination.png"
    _write(source, b"source")
    original_digest = _write(destination, b"original")
    journal = ConverterBatchJournal(tmp_path / "jobs")
    job_id = _job(journal, source)
    journal.reserve_destination(job_id, 0, str(destination))
    journal._update_entry(
        job_id, 0, status="publishing", pending_output_digest="a" * 64,
        previous_output_digest=original_digest,
    )

    assert journal.reconcile(job_id, 0) == "pending"
    assert destination.read_bytes() == b"original"


def test_crash_after_atomic_publish_before_journal_checkpoint_recovers(tmp_path):
    source = tmp_path / "source.png"
    output = tmp_path / "output.png"
    _write(source, b"source")
    _write(output, b"old output")
    journal = ConverterBatchJournal(tmp_path / "jobs")
    job_id = _job(journal, source)
    journal.reserve_destination(job_id, 0, str(output))

    class SimulatedCrash(Exception):
        pass

    def checkpoint_after_publish(_path):
        raise SimulatedCrash()

    with pytest.raises(SimulatedCrash):
        with staged_output_path(
            output,
            durable=True,
            before_publish=lambda staged: journal.begin_publication(
                job_id, 0, staged, jobs_module._digest_file(staged)
            ),
            after_publish=checkpoint_after_publish,
        ) as staged:
            Path(staged).write_bytes(b"new complete output")

    assert journal.entry(job_id, 0)["status"] == "publishing"
    assert journal.reconcile(job_id, 0) == "completed"
    assert journal.entry(job_id, 0)["output_digest"] == jobs_module._digest_file(output)


def test_reserved_destination_change_and_symlink_are_rejected(tmp_path):
    source = tmp_path / "source.png"
    destination = tmp_path / "destination.png"
    _write(source, b"source")
    journal = ConverterBatchJournal(tmp_path / "jobs")
    job_id = _job(journal, source)
    journal.reserve_destination(job_id, 0, str(destination))
    _write(destination, b"appeared after reservation")
    with pytest.raises(BatchJobError, match="changed since"):
        journal.reconcile(job_id, 0)

    link = tmp_path / "link.png"
    try:
        link.symlink_to(source)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation unavailable")
    other = _job(journal, source, suffix="_other")
    with pytest.raises(BatchJobError, match="symbolic-link"):
        journal.reserve_destination(other, 0, str(link))


def test_skip_policy_persists_the_existing_output_and_rejects_later_changes(tmp_path):
    source = tmp_path / "source.png"
    destination = tmp_path / "destination.png"
    _write(source, b"source")
    _write(destination, b"pre-existing output")
    journal = ConverterBatchJournal(tmp_path / "jobs")
    job_id = _job(journal, source, collision_policy="skip")
    journal.reserve_destination(job_id, 0, str(destination))
    journal.record_skipped(job_id, 0, str(destination))
    assert journal.reconcile(job_id, 0) == "completed"

    _write(destination, b"external edit")
    with pytest.raises(BatchJobError, match="changed or disappeared"):
        journal.reconcile(job_id, 0)


def test_global_job_lock_rejects_concurrent_claims(tmp_path):
    journal = ConverterBatchJournal(tmp_path / "jobs")
    with journal.claim():
        with pytest.raises(BatchJobBusy):
            with ConverterBatchJournal(tmp_path / "jobs").claim():
                pass


def test_journal_writes_fsync_file_and_parent_directory(tmp_path, monkeypatch):
    fsync_calls = []
    real_fsync = jobs_module.os.fsync
    monkeypatch.setattr(jobs_module.os, "fsync", lambda descriptor: fsync_calls.append(descriptor))
    directory_syncs = []
    monkeypatch.setattr(
        jobs_module, "_fsync_directory", lambda directory: directory_syncs.append(Path(directory))
    )
    source = tmp_path / "source.bin"
    source.write_bytes(b"bytes")
    journal = ConverterBatchJournal(tmp_path / "jobs")
    job_id = _job(journal, source)
    assert journal.get(job_id)["job_id"] == job_id
    assert fsync_calls
    expected_directory_syncs = (
        [tmp_path / "jobs", tmp_path / "jobs"]
        if os.name == "nt"
        else [tmp_path, tmp_path / "jobs", tmp_path / "jobs"]
    )
    assert directory_syncs == expected_directory_syncs
    monkeypatch.setattr(jobs_module.os, "fsync", real_fsync)


def test_list_resumable_skips_journal_that_disappears_during_stat(tmp_path, monkeypatch):
    source = tmp_path / "source.bin"
    source.write_bytes(b"bytes")
    journal = ConverterBatchJournal(tmp_path / "jobs")
    job_id = _job(journal, source)
    job_path = journal._path(job_id)
    original_stat = Path.stat
    calls = []

    def disappearing_stat(path, *args, **kwargs):
        if path == job_path and not calls:
            calls.append(path)
            raise OSError("journal disappeared")
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", disappearing_stat)
    assert journal.list_resumable() == []
    assert calls == [job_path]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("status", "completed"),
        ("destination", "/altered/output.png"),
        ("output_digest", "0" * 64),
    ],
)
def test_mutable_journal_entry_corruption_fails_integrity_check(tmp_path, field, value):
    source = tmp_path / "source.bin"
    source.write_bytes(b"bytes")
    journal = ConverterBatchJournal(tmp_path / "jobs")
    job_id = _job(journal, source)
    path = journal._path(job_id)
    record = journal.get(job_id)
    record["entries"][0][field] = value
    path.write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(BatchJobError, match="integrity check failed"):
        journal.get(job_id)


def test_persisted_worker_can_overwrite_its_source_and_resume_without_duplicate(tmp_path):
    source = tmp_path / "source.png"
    Image.new("RGBA", (4, 4), (20, 40, 60, 255)).save(source)
    original = source.read_bytes()
    journal = ConverterBatchJournal(tmp_path / "jobs")
    config = {
        "files": [str(source)],
        "target_format": "PNG",
        "target_ext": ".png",
        "output_dir": None,
        "input_root": None,
        "quality": 90,
        "resize": [1, 1],
        "keep_metadata": False,
        "dds_variant": "auto",
        "dds_array_layer": None,
        "tim_palette_index": None,
        "suffix": "",
        "source_aliases": {},
        "recipe": None,
        "collision_policy": "overwrite",
        "recipes_by_source": None,
    }
    job_id = journal.create(config, [str(source)])
    worker = ConverterWorker(
        files=[str(source)], target_format="PNG", target_ext=".png",
        resize=(1, 1), collision_policy="overwrite",
        batch_journal=journal, batch_job_id=job_id,
    )
    worker.run()
    assert source.read_bytes() != original
    assert journal.get(job_id)["state"] == "complete"
    output_digest = jobs_module._digest_file(source)

    resumed = ConverterWorker(
        files=[str(source)], target_format="PNG", target_ext=".png",
        resize=(1, 1), collision_policy="overwrite",
        batch_journal=journal, batch_job_id=job_id,
    )
    resumed.run()
    assert jobs_module._digest_file(source) == output_digest


def test_completed_item_resume_rejects_changed_non_inplace_input(tmp_path):
    source = tmp_path / "source.png"
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    Image.new("RGB", (2, 2), (10, 20, 30)).save(source)
    journal = ConverterBatchJournal(tmp_path / "jobs")
    config = {
        "files": [str(source)],
        "target_format": "PNG",
        "target_ext": ".png",
        "output_dir": str(output_dir),
        "input_root": None,
        "quality": 90,
        "resize": None,
        "keep_metadata": False,
        "dds_variant": "auto",
        "dds_array_layer": None,
        "tim_palette_index": None,
        "suffix": "",
        "source_aliases": {},
        "recipe": None,
        "collision_policy": "overwrite",
        "recipes_by_source": None,
    }
    job_id = journal.create(config, [str(source)])
    worker = ConverterWorker(
        files=[str(source)], target_format="PNG", target_ext=".png",
        output_dir=str(output_dir), batch_journal=journal, batch_job_id=job_id,
    )
    worker.run()
    output = output_dir / "source.png"
    digest = jobs_module._digest_file(output)
    Image.new("RGB", (3, 3), (100, 110, 120)).save(source)

    resumed = ConverterWorker(
        files=[str(source)], target_format="PNG", target_ext=".png",
        output_dir=str(output_dir), batch_journal=journal, batch_job_id=job_id,
    )
    resumed.run()
    assert journal.entry(job_id, 0)["status"] == "completed"
    assert jobs_module._digest_file(output) == digest
