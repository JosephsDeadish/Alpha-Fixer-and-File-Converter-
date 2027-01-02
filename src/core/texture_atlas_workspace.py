"""Versioned workspace manifests for grouping standalone texture-atlas projects.

The manifest stores stable IDs separately from the existing v1 atlas project
files, so they remain readable by older application versions. Region IDs map
to the corresponding region-list indexes in each referenced project, guarded
by hashes of the original validated region definitions. Consumers must call
``resolve_region_ids`` before binding IDs to regions; it rejects edits and
reordering instead of silently assigning an old ID to a different region.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path, PureWindowsPath
import uuid

from . import texture_atlas
from .atomic_output import staged_output_path

FORMAT = "formatomancer-texture-atlas-workspace"
VERSION = 1
MAX_WORKSPACE_BYTES = 1 * 1024 * 1024
MAX_WORKSPACE_ATLASES = 4096
MAX_WORKSPACE_REGIONS = texture_atlas.MAX_REGIONS
MAX_CORRESPONDENCE_BYTES = 256 * 1024
MAX_WORKSPACE_LINKS = 4096
MAX_WORKSPACE_LINK_BYTES = 1024 * 1024
MAX_WORKSPACE_LAYOUT_BYTES = 2 * 1024 * 1024
_MIGRATION_NAMESPACE = uuid.UUID("13f70cf7-3e5a-5e7d-b5ef-2a0450d8be16")


def _is_uuid(value):
    if type(value) is not str:
        return False
    try:
        return str(uuid.UUID(value)) == value
    except (ValueError, AttributeError):
        return False


def _project_reference(value):
    if (type(value) is not str or not value or len(value) > 4096
            or "\0" in value or "\\" in value):
        raise ValueError("Invalid workspace project reference")
    path = Path(value)
    windows_path = PureWindowsPath(value)
    if (path.is_absolute() or windows_path.is_absolute() or windows_path.drive
            or any(part in ("", ".", "..") for part in value.split("/"))):
        raise ValueError("Workspace project references must stay within the workspace")
    return value


def validate_workspace(document):
    """Validate a workspace manifest without coercing or changing its IDs."""
    expected = {"format", "version", "id", "atlases"}
    if type(document) is not dict or set(document) != expected:
        raise ValueError("Invalid atlas workspace fields")
    if (document["format"] != FORMAT or type(document["version"]) is not int
            or document["version"] != VERSION):
        raise ValueError("Unsupported atlas workspace format/version")
    if not _is_uuid(document["id"]):
        raise ValueError("Invalid atlas workspace ID")
    atlases = document["atlases"]
    if type(atlases) is not list or len(atlases) > MAX_WORKSPACE_ATLASES:
        raise ValueError("Invalid or oversized atlas workspace")

    atlas_ids = set()
    references = set()
    region_ids = set()
    for atlas in atlases:
        if (type(atlas) is not dict
                or set(atlas) != {
                    "id", "project", "source_identity", "region_ids",
                    "region_signatures",
                }):
            raise ValueError("Invalid workspace atlas fields")
        if not _is_uuid(atlas["id"]) or atlas["id"] in atlas_ids:
            raise ValueError("Invalid or duplicate workspace atlas ID")
        atlas_ids.add(atlas["id"])
        reference = _project_reference(atlas["project"])
        if reference in references:
            raise ValueError("Duplicate workspace project reference")
        references.add(reference)
        source_identity = atlas["source_identity"]
        if (type(source_identity) is not str or len(source_identity) != 64
                or any(char not in "0123456789abcdef"
                       for char in source_identity)):
            raise ValueError("Invalid workspace atlas source identity")
        ids = atlas["region_ids"]
        if type(ids) is not list or len(ids) > MAX_WORKSPACE_REGIONS:
            raise ValueError("Invalid or oversized workspace region IDs")
        signatures = atlas["region_signatures"]
        if (type(signatures) is not list or len(signatures) != len(ids)
                or any(type(signature) is not str or len(signature) != 64
                       or any(char not in "0123456789abcdef" for char in signature)
                       for signature in signatures)):
            raise ValueError("Invalid workspace region definition signatures")
        for region_id in ids:
            if not _is_uuid(region_id) or region_id in region_ids:
                raise ValueError("Invalid or duplicate workspace region ID")
            region_ids.add(region_id)
    return document


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate workspace field: {key}")
        result[key] = value
    return result


def _read_json(path):
    with open(path, "rb") as stream:
        payload = stream.read(MAX_WORKSPACE_BYTES + 1)
    if len(payload) > MAX_WORKSPACE_BYTES:
        raise ValueError("Atlas workspace exceeds the 1 MiB limit")
    try:
        return json.loads(
            payload,
            object_pairs_hook=_unique_object,
            parse_constant=lambda value: (_ for _ in ()).throw(
                ValueError(f"Invalid JSON constant: {value}")),
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("Invalid atlas workspace JSON") from error


def read_workspace(path):
    """Read and validate a bounded, unambiguous workspace manifest."""
    return validate_workspace(_read_json(path))


def write_workspace(path, document):
    """Atomically publish a validated manifest, replacing only a complete file."""
    validate_workspace(document)
    payload = json.dumps(
        document, ensure_ascii=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    if len(payload) > MAX_WORKSPACE_BYTES:
        raise ValueError("Atlas workspace exceeds the 1 MiB limit")
    with staged_output_path(path, preserve_existing_mode=True) as staged:
        with open(staged, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())


def validate_correspondence_template(document, workspace):
    """Validate a reusable explicit workspace source/target selection."""
    validate_workspace(workspace)
    if (type(document) is not dict or set(document) != {
            "format", "version", "workspace_id", "source", "targets", "mirror"
    } or document["format"] != "formatomancer-atlas-correspondence"
            or type(document["version"]) is not int or document["version"] != 1
            or document["workspace_id"] != workspace["id"]
            or type(document["mirror"]) is not bool):
        raise ValueError("Invalid or mismatched correspondence template")
    region_ids = {
        (atlas["id"], region_id)
        for atlas in workspace["atlases"] for region_id in atlas["region_ids"]
    }

    def reference(value):
        if (type(value) is not list or len(value) != 2
                or any(type(part) is not str for part in value)
                or tuple(value) not in region_ids):
            raise ValueError("Correspondence template contains an unknown region")
        return tuple(value)

    source = reference(document["source"])
    targets = document["targets"]
    if type(targets) is not list or not 1 <= len(targets) <= MAX_WORKSPACE_REGIONS:
        raise ValueError("Invalid correspondence targets")
    target_refs = [reference(target) for target in targets]
    if len(set(target_refs)) != len(target_refs):
        raise ValueError("Duplicate correspondence target")
    return source, target_refs, document["mirror"]


def write_correspondence_template(path, document, workspace):
    validate_correspondence_template(document, workspace)
    payload = json.dumps(document, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(payload) > MAX_CORRESPONDENCE_BYTES:
        raise ValueError("Correspondence template is too large")
    with staged_output_path(path, preserve_existing_mode=True) as staged:
        with open(staged, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())


def read_correspondence_template(path, workspace):
    with open(path, "rb") as stream:
        payload = stream.read(MAX_CORRESPONDENCE_BYTES + 1)
    if len(payload) > MAX_CORRESPONDENCE_BYTES:
        raise ValueError("Correspondence template is too large")
    try:
        document = json.loads(payload, object_pairs_hook=_unique_object)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("Invalid correspondence template JSON") from error
    return validate_correspondence_template(document, workspace)


def _validate_workspace_seam_links(seam_links, workspace):
    validate_workspace(workspace)
    if (type(seam_links) is not list
            or len(seam_links) > MAX_WORKSPACE_LINKS):
        raise ValueError("Invalid or oversized workspace seam links")
    region_refs = {
        (atlas["id"], region_id)
        for atlas in workspace["atlases"] for region_id in atlas["region_ids"]
    }
    allowed_edges = {"left", "right", "top", "bottom"}
    allowed_alignment = {"normalized", "start", "center"}
    ids, pairs, normalized = set(), set(), []

    def reference(value):
        if (type(value) not in (list, tuple) or len(value) != 2
                or any(type(part) is not str for part in value)
                or tuple(value) not in region_refs):
            raise ValueError("Workspace seam link contains an unknown region")
        return tuple(value)

    for link in seam_links:
        if (type(link) is not dict or set(link) != {
                "id", "first", "first_edge", "second", "second_edge",
                "alignment", "reverse", "offset", "wrap", "unify_corners",
        } or not _is_uuid(link["id"]) or link["id"] in ids
                or type(link["first_edge"]) is not str
                or link["first_edge"] not in allowed_edges
                or type(link["second_edge"]) is not str
                or link["second_edge"] not in allowed_edges
                or type(link["alignment"]) is not str
                or link["alignment"] not in allowed_alignment
                or type(link["reverse"]) is not bool
                or type(link["wrap"]) is not bool
                or type(link["unify_corners"]) is not bool
                or type(link["offset"]) is not int
                or not -500_000 <= link["offset"] <= 500_000):
            raise ValueError("Invalid or duplicate workspace seam link")
        ids.add(link["id"])
        first, second = reference(link["first"]), reference(link["second"])
        if first == second:
            raise ValueError("Workspace seam link endpoints must be distinct")
        pair = (
            first, link["first_edge"], second, link["second_edge"],
        )
        if pair in pairs:
            raise ValueError("Duplicate workspace seam edge correspondence")
        pairs.add(pair)
        normalized.append({
            "id": link["id"], "first": first,
            "first_edge": link["first_edge"], "second": second,
            "second_edge": link["second_edge"], "alignment": link["alignment"],
            "reverse": link["reverse"], "offset": link["offset"],
            "wrap": link["wrap"], "unify_corners": link["unify_corners"],
        })
    return normalized


def _validate_workspace_links(document, workspace):
    validate_workspace(workspace)
    if (type(document) is not dict or set(document) not in (
            {"format", "version", "workspace_id", "links"},
            {"format", "version", "workspace_id", "links", "seams"},
    ) or document["format"] != "formatomancer-texture-atlas-workspace-links"
            or type(document["version"]) is not int or document["version"] != 1
            or document["workspace_id"] != workspace["id"]
            or type(document["links"]) is not list
            or len(document["links"]) > MAX_WORKSPACE_LINKS):
        raise ValueError("Invalid or mismatched workspace region links")
    _validate_workspace_seam_links(document.get("seams", []), workspace)
    region_refs = {
        (atlas["id"], region_id)
        for atlas in workspace["atlases"] for region_id in atlas["region_ids"]
    }
    link_ids = set()
    endpoint_pairs = set()
    normalized = []
    for link in document["links"]:
        if (type(link) is not dict or set(link) != {
                "id", "source", "target", "mirror"
        } or not _is_uuid(link["id"]) or link["id"] in link_ids
                or type(link["mirror"]) is not bool):
            raise ValueError("Invalid or duplicate workspace region link")
        link_ids.add(link["id"])

        def reference(value):
            if (type(value) is not list or len(value) != 2
                    or any(type(part) is not str for part in value)
                    or tuple(value) not in region_refs):
                raise ValueError("Workspace link contains an unknown region")
            return tuple(value)

        source = reference(link["source"])
        target = reference(link["target"])
        pair = (source, target)
        if source == target or pair in endpoint_pairs:
            raise ValueError("Workspace link endpoints must be distinct and unique")
        endpoint_pairs.add(pair)
        normalized.append({
            "id": link["id"], "source": source, "target": target,
            "mirror": link["mirror"],
        })
    return normalized


def write_workspace_links(path, document, workspace):
    """Atomically persist directed region links, pinned to workspace stable IDs."""
    _validate_workspace_links(document, workspace)
    payload = json.dumps(
        document, ensure_ascii=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    if len(payload) > MAX_WORKSPACE_LINK_BYTES:
        raise ValueError("Workspace region links are too large")
    with staged_output_path(path, preserve_existing_mode=True) as staged:
        with open(staged, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())


def read_workspace_links(path, workspace):
    """Read bounded, unambiguous links only when their workspace identity matches."""
    with open(path, "rb") as stream:
        payload = stream.read(MAX_WORKSPACE_LINK_BYTES + 1)
    if len(payload) > MAX_WORKSPACE_LINK_BYTES:
        raise ValueError("Workspace region links are too large")
    try:
        document = json.loads(
            payload, object_pairs_hook=_unique_object,
            parse_constant=lambda value: (_ for _ in ()).throw(
                ValueError(f"Invalid JSON constant: {value}")),
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("Invalid workspace region links JSON") from error
    return _validate_workspace_links(document, workspace)


def read_workspace_seam_links(path, workspace):
    """Read persisted edge correspondences, retaining legacy link-file support."""
    document = _read_json(path)
    _validate_workspace_links(document, workspace)
    return _validate_workspace_seam_links(document.get("seams", []), workspace)


def _validate_workspace_layout_template(document, workspace):
    from .texture_atlas_presets import validate_material_settings

    if workspace is not None:
        validate_workspace(workspace)
    if (type(document) is not dict or set(document) != {
            "format", "version", "workspace_id", "source", "targets", "mapping"
    } or document["format"] != "formatomancer-atlas-workspace-layout"
            or type(document["version"]) is not int or document["version"] != 1
            or not _is_uuid(document["workspace_id"])
            or (workspace is not None
                and document["workspace_id"] != workspace["id"])):
        raise ValueError("Invalid or mismatched workspace layout template")
    region_refs = ({
        (atlas["id"], region_id)
        for atlas in workspace["atlases"] for region_id in atlas["region_ids"]
    } if workspace is not None else None)

    def reference(value):
        if (type(value) is not list or len(value) != 2
                or any(type(part) is not str for part in value)
                or any(not _is_uuid(part) for part in value)
                or (region_refs is not None and tuple(value) not in region_refs)):
            raise ValueError("Workspace layout contains an unknown region")
        return tuple(value)

    source = reference(document["source"])
    targets = document["targets"]
    if type(targets) is not list or not 1 <= len(targets) <= MAX_WORKSPACE_REGIONS:
        raise ValueError("Invalid workspace layout targets")
    normalized_targets = []
    seen = set()
    for target in targets:
        if (type(target) is not dict or set(target) != {
                "region", "mirror", "landmarks"
        } or type(target["mirror"]) is not bool):
            raise ValueError("Invalid workspace layout target")
        region = reference(target["region"])
        if region in seen:
            raise ValueError("Duplicate workspace layout target")
        seen.add(region)
        landmarks = target["landmarks"]
        if landmarks is not None:
            if (type(landmarks) is not list or len(landmarks) != 4
                    or any(type(point) is not list or len(point) != 2
                           or any(type(value) not in (int, float)
                                  or isinstance(value, bool)
                                  or not math.isfinite(value)
                                  or not 0 <= value <= 1
                                  for value in point)
                           for point in landmarks)):
                raise ValueError("Invalid workspace layout landmarks")
            landmarks = [
                [float(value) for value in point] for point in landmarks
            ]
        normalized_targets.append({
            "region": region, "mirror": target["mirror"],
            "landmarks": landmarks,
        })
    mapping = validate_material_settings(document["mapping"])
    return {
        "source": source, "targets": normalized_targets, "mapping": mapping,
    }


def write_workspace_layout_template(path, document, workspace):
    """Atomically save a reusable workspace-specific region and mapping layout."""
    _validate_workspace_layout_template(document, workspace)
    payload = json.dumps(
        document, ensure_ascii=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    if len(payload) > MAX_WORKSPACE_LAYOUT_BYTES:
        raise ValueError("Workspace layout template is too large")
    with staged_output_path(path, preserve_existing_mode=True) as staged:
        with open(staged, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())


def read_workspace_layout_template(path, workspace):
    """Read a bounded layout, rejecting stale IDs or a different workspace."""
    with open(path, "rb") as stream:
        payload = stream.read(MAX_WORKSPACE_LAYOUT_BYTES + 1)
    if len(payload) > MAX_WORKSPACE_LAYOUT_BYTES:
        raise ValueError("Workspace layout template is too large")
    try:
        document = json.loads(payload, object_pairs_hook=_unique_object)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("Invalid workspace layout template JSON") from error
    return _validate_workspace_layout_template(document, workspace)


def read_workspace_layout_template_for_rebinding(path):
    """Read layout data without binding its stable IDs to a destination workspace."""
    with open(path, "rb") as stream:
        payload = stream.read(MAX_WORKSPACE_LAYOUT_BYTES + 1)
    if len(payload) > MAX_WORKSPACE_LAYOUT_BYTES:
        raise ValueError("Workspace layout template is too large")
    try:
        document = json.loads(payload, object_pairs_hook=_unique_object)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("Invalid workspace layout template JSON") from error
    normalized = _validate_workspace_layout_template(document, None)
    return document, normalized


def rebind_workspace_layout_template(document, destination_workspace, mapping):
    """Rebind every template region only through an explicit one-to-one mapping."""
    from .texture_atlas_presets import validate_material_settings

    validate_workspace(destination_workspace)
    normalized = _validate_workspace_layout_template(document, None)
    required = {normalized["source"]} | {
        target["region"] for target in normalized["targets"]
    }
    if type(mapping) is not dict or set(mapping) != required:
        raise ValueError("Template rebinding must map every referenced region")
    available = {
        (atlas["id"], region_id)
        for atlas in destination_workspace["atlases"]
        for region_id in atlas["region_ids"]
    }
    rebound = {}
    for old_reference, new_reference in mapping.items():
        if (type(old_reference) is not tuple or len(old_reference) != 2
                or type(new_reference) is not tuple or len(new_reference) != 2
                or any(type(part) is not str for part in (*old_reference, *new_reference))
                or new_reference not in available):
            raise ValueError("Template rebinding contains an unknown stable region")
        rebound[old_reference] = new_reference
    if len(set(rebound.values())) != len(rebound):
        raise ValueError("Template rebinding must use unique destination regions")
    source = rebound[normalized["source"]]
    targets = [{
        "region": rebound[target["region"]],
        "mirror": target["mirror"],
        "landmarks": target["landmarks"],
    } for target in normalized["targets"]]
    mapping_settings = validate_material_settings(normalized["mapping"])
    result = {
        "format": "formatomancer-atlas-workspace-layout",
        "version": 1,
        "workspace_id": destination_workspace["id"],
        "source": list(source),
        "targets": [{
            "region": list(target["region"]),
            "mirror": target["mirror"],
            "landmarks": target["landmarks"],
        } for target in targets],
        "mapping": mapping_settings,
    }
    _validate_workspace_layout_template(result, destination_workspace)
    return result


def _read_legacy_project(path):
    """Strictly parse an existing v1 atlas file using its authoritative validator."""
    with open(path, "rb") as stream:
        payload = stream.read(texture_atlas.MAX_PROJECT_BYTES + 1)
    if len(payload) > texture_atlas.MAX_PROJECT_BYTES:
        raise ValueError("Atlas project exceeds the 96 MiB limit")
    try:
        document = json.loads(
            payload,
            object_pairs_hook=_unique_object,
            parse_constant=lambda value: (_ for _ in ()).throw(
                ValueError(f"Invalid JSON constant: {value}")),
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("Invalid atlas project JSON") from error
    if (type(document) is not dict or type(document.get("version")) is not int
            or document.get("version") != 1):
        raise ValueError("Only existing v1 atlas projects can be migrated")
    return texture_atlas._validate_project(document)


def _read_workspace_project(path):
    with open(path, "rb") as stream:
        signature = stream.read(4)
    if not signature.startswith(b"PK"):
        return _read_legacy_project(path)
    document = texture_atlas.load_project(path)
    try:
        return dict(document)
    finally:
        document.close()


def _legacy_atlas_id(reference, document):
    descriptor = json.dumps(
        [reference, document["source"], document["size"]],
        ensure_ascii=True, separators=(",", ":"),
    )
    return str(uuid.uuid5(_MIGRATION_NAMESPACE, descriptor))


def _source_identity(document):
    descriptor = json.dumps(
        [document["source"], document["size"]],
        ensure_ascii=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(descriptor).hexdigest()


def _legacy_region_ids(atlas_id, regions):
    ids = []
    seen = {}
    for region in regions:
        fingerprint = json.dumps(
            region, ensure_ascii=True, sort_keys=True, separators=(",", ":"),
        )
        duplicate_number = seen.get(fingerprint, 0)
        seen[fingerprint] = duplicate_number + 1
        ids.append(str(uuid.uuid5(
            uuid.UUID(atlas_id), f"{fingerprint}\0{duplicate_number}",
        )))
    return ids


def _region_signature(region):
    canonical = json.dumps(
        region, ensure_ascii=True, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def resolve_region_ids(workspace_path, atlas_id):
    """Return ``(region_id, region)`` pairs only while saved definitions match.

    The region-ID array is index-based for compatibility with the legacy atlas
    format. Signatures pin each index to its validated original definition, so
    editing or reordering regions fails closed rather than rebinding IDs. The
    referenced project is resolved from the manifest, not caller-selected.
    """
    workspace = read_workspace(workspace_path)
    atlas_entry = next(
        (atlas for atlas in workspace["atlases"] if atlas["id"] == atlas_id),
        None,
    )
    if atlas_entry is None:
        raise ValueError("Atlas ID is not present in this workspace")
    workspace_directory = Path(workspace_path).absolute().parent.resolve()
    project_path = (workspace_directory / atlas_entry["project"]).resolve()
    if not project_path.is_relative_to(workspace_directory):
        raise ValueError("Workspace project resolves outside the workspace")
    project = _read_workspace_project(project_path)
    if _source_identity(project) != atlas_entry["source_identity"]:
        raise ValueError(
            "Referenced atlas project source identity does not match the workspace",
        )
    regions = project["regions"]
    signatures = [_region_signature(region) for region in regions]
    if signatures != atlas_entry["region_signatures"]:
        raise ValueError(
            "Atlas region definitions changed; refusing index-based ID rebinding",
        )
    return list(zip(atlas_entry["region_ids"], regions))


def reconcile_atlas(
        workspace_path, atlas_id, replacement_project_path,
        replacement_reference, region_mapping):
    """Rebind an atlas only through explicit old-ID to replacement-index choices.

    Existing IDs omitted from ``region_mapping`` are retired. Replacement
    regions without a supplied old ID receive new deterministic IDs; no
    similarity-based matching is attempted. The manifest is updated only after
    the replacement reference, project, and complete mapping validate.
    """
    workspace = read_workspace(workspace_path)
    atlas_entry = next(
        (atlas for atlas in workspace["atlases"] if atlas["id"] == atlas_id),
        None,
    )
    if atlas_entry is None:
        raise ValueError("Atlas ID is not present in this workspace")
    if type(region_mapping) is not dict:
        raise ValueError("Region mapping must be a dictionary")

    replacement_reference = _project_reference(replacement_reference)
    for atlas in workspace["atlases"]:
        if atlas is not atlas_entry and atlas["project"] == replacement_reference:
            raise ValueError("Replacement project reference is already in use")

    workspace_directory = Path(workspace_path).absolute().parent.resolve()
    expected_path = (workspace_directory / replacement_reference).resolve()
    supplied_path = Path(replacement_project_path).absolute().resolve()
    if not expected_path.is_relative_to(workspace_directory):
        raise ValueError("Workspace project resolves outside the workspace")
    if supplied_path != expected_path:
        raise ValueError("Replacement project path does not match its workspace reference")

    project = _read_workspace_project(supplied_path)
    regions = project["regions"]
    old_ids = set(atlas_entry["region_ids"])
    assigned = {}
    for old_id, new_index in region_mapping.items():
        if type(old_id) is not str or old_id not in old_ids:
            raise ValueError("Region mapping contains an unknown old region ID")
        if type(new_index) is not int or not 0 <= new_index < len(regions):
            raise ValueError("Region mapping index is outside the replacement project")
        if new_index in assigned:
            raise ValueError("Region mapping assigns multiple IDs to one region")
        assigned[new_index] = old_id

    identity = _source_identity(project)
    new_ids = [None] * len(regions)
    for index, old_id in assigned.items():
        new_ids[index] = old_id
    used_ids = set(old_ids)
    for index, region in enumerate(regions):
        if new_ids[index] is not None:
            continue
        signature = _region_signature(region)
        salt = 0
        while True:
            candidate = str(uuid.uuid5(
                uuid.UUID(atlas_id),
                f"new-region\0{replacement_reference}\0{identity}\0"
                f"{index}\0{signature}\0{salt}",
            ))
            if candidate not in used_ids:
                break
            salt += 1
        new_ids[index] = candidate
        used_ids.add(candidate)

    atlas_entry.update({
        "project": replacement_reference,
        "source_identity": identity,
        "region_ids": new_ids,
        "region_signatures": [_region_signature(region) for region in regions],
    })
    validate_workspace(workspace)
    write_workspace(workspace_path, workspace)
    return workspace


def migrate_legacy_projects(projects):
    """Create a workspace manifest from one or more validated v1 atlas files.

    ``projects`` is an iterable of ``(file_path, workspace_relative_reference)``
    pairs. Migration is read-only: it does not rewrite legacy project files or
    publish the returned manifest. Generated IDs are deterministic for the
    same references and legacy contents; subsequent edits should preserve the
    IDs in the manifest rather than rerunning migration.
    """
    atlas_entries = []
    workspace_ids = []
    references = set()
    for file_path, reference in projects:
        if len(atlas_entries) >= MAX_WORKSPACE_ATLASES:
            raise ValueError("Atlas workspace exceeds the atlas-count limit")
        reference = _project_reference(reference)
        if reference in references:
            raise ValueError("Duplicate workspace project reference")
        references.add(reference)
        project = _read_legacy_project(file_path)
        atlas_id = _legacy_atlas_id(reference, project)
        workspace_ids.append(atlas_id)
        atlas_entries.append({
            "id": atlas_id,
            "project": reference,
            "source_identity": _source_identity(project),
            "region_ids": _legacy_region_ids(atlas_id, project["regions"]),
            "region_signatures": [
                _region_signature(region) for region in project["regions"]
            ],
        })
    workspace_id = str(uuid.uuid5(
        _MIGRATION_NAMESPACE, "workspace\0" + "\0".join(workspace_ids),
    ))
    return validate_workspace({
        "format": FORMAT,
        "version": VERSION,
        "id": workspace_id,
        "atlases": atlas_entries,
    })
