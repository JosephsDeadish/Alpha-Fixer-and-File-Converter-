"""Bounded durable history for multi-file texture-atlas workspace edits."""
from __future__ import annotations

import base64
import binascii
import json
import os
from pathlib import Path, PurePosixPath

from .atomic_output import staged_output_path
from .texture_atlas_workspace import _is_uuid

FORMAT = "formatomancer-texture-atlas-workspace-history"
VERSION = 1
MAX_HISTORY_BYTES = 96 * 1024 * 1024
MAX_TRANSACTIONS = 5
MAX_TRANSACTION_BYTES = 12 * 1024 * 1024


def _decode_payload(value, name):
    if type(value) is not str:
        raise ValueError(f"Invalid workspace history {name}")
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as error:
        raise ValueError(f"Invalid workspace history {name}") from error


def _encode_transaction(transaction, workspace_directory):
    if type(transaction) is not dict or not {
            "before_manifest", "after_manifest", "before_projects",
            "after_projects"} <= set(transaction):
        raise ValueError("Invalid workspace history transaction")
    if (type(transaction["before_manifest"]) is not bytes
            or type(transaction["after_manifest"]) is not bytes):
        raise ValueError("Invalid workspace history manifest bytes")
    before = transaction["before_projects"]
    after = transaction["after_projects"]
    if type(before) is not dict or type(after) is not dict or set(before) != set(after):
        raise ValueError("Invalid workspace history project snapshots")
    projects = {}
    size = len(transaction["before_manifest"]) + len(transaction["after_manifest"])
    for path, before_bytes in before.items():
        project_path = Path(path).absolute().resolve()
        if not project_path.is_relative_to(workspace_directory):
            raise ValueError("Workspace history project escapes its workspace")
        reference = project_path.relative_to(workspace_directory).as_posix()
        if not reference or any(part in ("", ".", "..") for part in reference.split("/")):
            raise ValueError("Invalid workspace history project reference")
        after_bytes = after[path]
        if type(before_bytes) is not bytes or type(after_bytes) is not bytes:
            raise ValueError("Invalid workspace history project bytes")
        size += len(before_bytes) + len(after_bytes)
        projects[reference] = {
            "before": base64.b64encode(before_bytes).decode("ascii"),
            "after": base64.b64encode(after_bytes).decode("ascii"),
        }
    if size > MAX_TRANSACTION_BYTES:
        raise ValueError("Workspace transaction exceeds the durable history limit")
    return {
        "before_manifest": base64.b64encode(
            transaction["before_manifest"]
        ).decode("ascii"),
        "after_manifest": base64.b64encode(
            transaction["after_manifest"]
        ).decode("ascii"),
        "projects": projects,
    }


def _decode_transaction(transaction, workspace_directory):
    if type(transaction) is not dict or set(transaction) != {
            "before_manifest", "after_manifest", "projects"}:
        raise ValueError("Invalid workspace history transaction")
    before_manifest = _decode_payload(transaction["before_manifest"], "manifest")
    after_manifest = _decode_payload(transaction["after_manifest"], "manifest")
    if type(transaction["projects"]) is not dict:
        raise ValueError("Invalid workspace history project snapshots")
    before_projects = {}
    after_projects = {}
    size = len(before_manifest) + len(after_manifest)
    for reference, snapshots in transaction["projects"].items():
        path = PurePosixPath(reference) if type(reference) is str else None
        if (path is None or not reference or path.is_absolute()
                or any(part in ("", ".", "..") for part in path.parts)):
            raise ValueError("Invalid workspace history project reference")
        if type(snapshots) is not dict or set(snapshots) != {"before", "after"}:
            raise ValueError("Invalid workspace history project snapshots")
        project = (workspace_directory / Path(*path.parts)).resolve()
        if not project.is_relative_to(workspace_directory):
            raise ValueError("Workspace history project escapes its workspace")
        before = _decode_payload(snapshots["before"], "project snapshot")
        after = _decode_payload(snapshots["after"], "project snapshot")
        size += len(before) + len(after)
        before_projects[project] = before
        after_projects[project] = after
    if size > MAX_TRANSACTION_BYTES:
        raise ValueError("Workspace transaction exceeds the durable history limit")
    return {
        "before_manifest": before_manifest,
        "after_manifest": after_manifest,
        "before_projects": before_projects,
        "after_projects": after_projects,
    }


def write_history(path, workspace_id, transactions, index, pending=None):
    """Atomically save validated completed and in-flight transaction snapshots."""
    if not _is_uuid(workspace_id):
        raise ValueError("Invalid workspace history identity")
    if type(transactions) is not list or len(transactions) > MAX_TRANSACTIONS:
        raise ValueError("Invalid or oversized workspace history")
    if type(index) is not int or not 0 <= index <= len(transactions):
        raise ValueError("Invalid workspace history position")
    directory = Path(path).absolute().parent.resolve()
    encoded = {
        "format": FORMAT,
        "version": VERSION,
        "workspace_id": workspace_id,
        "index": index,
        "transactions": [
            _encode_transaction(item, directory) for item in transactions
        ],
        "pending": (
            _encode_transaction(pending, directory) if pending is not None else None
        ),
    }
    payload = json.dumps(
        encoded, ensure_ascii=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    if len(payload) > MAX_HISTORY_BYTES:
        raise ValueError("Workspace history exceeds the 96 MiB limit")
    with staged_output_path(path, preserve_existing_mode=True) as staged:
        with open(staged, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())


def read_history(path, workspace_directory, workspace_id):
    """Read bounded durable history only when it belongs to this workspace."""
    with open(path, "rb") as stream:
        payload = stream.read(MAX_HISTORY_BYTES + 1)
    if len(payload) > MAX_HISTORY_BYTES:
        raise ValueError("Workspace history exceeds the 96 MiB limit")
    try:
        document = json.loads(payload)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("Invalid workspace history JSON") from error
    if (type(document) is not dict
            or set(document) != {
                "format", "version", "workspace_id", "index",
                "transactions", "pending",
            }
            or document["format"] != FORMAT
            or type(document["version"]) is not int
            or document["version"] != VERSION
            or document["workspace_id"] != workspace_id
            or type(document["index"]) is not int
            or type(document["transactions"]) is not list
            or len(document["transactions"]) > MAX_TRANSACTIONS
            or not 0 <= document["index"] <= len(document["transactions"])):
        raise ValueError("Workspace history does not match this workspace")
    directory = Path(workspace_directory).absolute().resolve()
    transactions = [
        _decode_transaction(item, directory)
        for item in document["transactions"]
    ]
    pending = (
        _decode_transaction(document["pending"], directory)
        if document["pending"] is not None else None
    )
    return {
        "transactions": transactions,
        "index": document["index"],
        "pending": pending,
    }
