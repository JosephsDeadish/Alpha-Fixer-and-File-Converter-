import json
import uuid
from unittest.mock import Mock

import pytest

from src.core.texture_atlas import save_project
from src.core.texture_atlas_workspace import (
    FORMAT,
    VERSION,
    migrate_legacy_projects,
    reconcile_atlas,
    read_correspondence_template,
    read_workspace_layout_template,
    read_workspace_links,
    read_workspace_seam_links,
    read_workspace,
    rebind_workspace_layout_template,
    read_workspace_layout_template_for_rebinding,
    resolve_region_ids,
    validate_workspace,
    write_correspondence_template,
    write_workspace_layout_template,
    write_workspace_links,
    write_workspace,
)
from src.core.texture_atlas_presets import MATERIAL_PRESET_DEFAULTS
from src.core.texture_atlas_workspace_history import read_history, write_history


def _legacy_project(path, source, regions):
    save_project(path, source, (32, 24), regions)
    return path.read_bytes()


def test_correspondence_template_validates_workspace_and_stable_ids(tmp_path):
    project = tmp_path / "atlas.json"
    _legacy_project(project, "/assets/a.png", [
        {"name": "A", "x": 0, "y": 0, "width": 4, "height": 4},
        {"name": "B", "x": 4, "y": 0, "width": 4, "height": 4},
    ])
    workspace = migrate_legacy_projects([(project, "atlas.json")])
    atlas = workspace["atlases"][0]
    source = [atlas["id"], atlas["region_ids"][0]]
    target = [atlas["id"], atlas["region_ids"][1]]
    document = {
        "format": "formatomancer-atlas-correspondence", "version": 1,
        "workspace_id": workspace["id"], "source": source, "targets": [target],
        "mirror": True,
    }
    path = tmp_path / "selection.json"
    write_correspondence_template(path, document, workspace)
    assert read_correspondence_template(path, workspace) == (
        tuple(source), [tuple(target)], True,
    )
    saved = path.read_bytes()
    with pytest.raises(ValueError, match="Duplicate"):
        write_correspondence_template(
            path, dict(document, targets=[target, target]), workspace,
        )
    assert path.read_bytes() == saved
    with pytest.raises(ValueError, match="mismatched"):
        read_correspondence_template(path, dict(workspace, id=str(uuid.uuid4())))
    with pytest.raises(ValueError, match="unknown region"):
        write_correspondence_template(
            path, dict(document, source=[atlas["id"], str(uuid.uuid4())]),
            workspace,
        )


def test_workspace_region_links_validate_stable_endpoints_and_mirroring(tmp_path):
    first = tmp_path / "first.atlas.json"
    second = tmp_path / "second.atlas.json"
    _legacy_project(first, "/assets/first.png", [
        {"name": "Source", "x": 0, "y": 0, "width": 4, "height": 4},
    ])
    _legacy_project(second, "/assets/second.png", [
        {"name": "Target", "x": 4, "y": 0, "width": 4, "height": 4},
    ])
    workspace = migrate_legacy_projects([
        (first, "first.atlas.json"), (second, "second.atlas.json"),
    ])
    source_atlas, target_atlas = workspace["atlases"]
    source = [source_atlas["id"], source_atlas["region_ids"][0]]
    target = [target_atlas["id"], target_atlas["region_ids"][0]]
    document = {
        "format": "formatomancer-texture-atlas-workspace-links",
        "version": 1, "workspace_id": workspace["id"],
        "links": [{
            "id": str(uuid.uuid4()), "source": source,
            "target": target, "mirror": True,
        }],
    }
    path = tmp_path / "workspace.links.json"
    write_workspace_links(path, document, workspace)
    assert read_workspace_links(path, workspace) == [{
        "id": document["links"][0]["id"],
        "source": tuple(source), "target": tuple(target), "mirror": True,
    }]
    saved = path.read_bytes()

    with pytest.raises(ValueError, match="distinct and unique"):
        write_workspace_links(path, {
            **document, "links": [
                document["links"][0],
                {**document["links"][0], "id": str(uuid.uuid4())},
            ],
        }, workspace)
    assert path.read_bytes() == saved
    with pytest.raises(ValueError, match="mismatched"):
        read_workspace_links(path, dict(workspace, id=str(uuid.uuid4())))
    with pytest.raises(ValueError, match="unknown region"):
        write_workspace_links(path, {
            **document,
            "links": [{
                **document["links"][0],
                "target": [target[0], str(uuid.uuid4())],
            }],
        }, workspace)


def test_workspace_seam_graph_roundtrips_orientation_corners_and_legacy_links(
        tmp_path):
    first = tmp_path / "left.atlas.json"
    second = tmp_path / "right.atlas.json"
    _legacy_project(first, "/assets/left.png", [
        {"name": "Left", "x": 0, "y": 0, "width": 4, "height": 4},
    ])
    _legacy_project(second, "/assets/right.png", [
        {"name": "Right", "x": 4, "y": 0, "width": 4, "height": 4},
    ])
    workspace = migrate_legacy_projects([
        (first, "left.atlas.json"), (second, "right.atlas.json"),
    ])
    first_atlas, second_atlas = workspace["atlases"]
    seam = {
        "id": str(uuid.uuid4()),
        "first": [first_atlas["id"], first_atlas["region_ids"][0]],
        "first_edge": "right",
        "second": [second_atlas["id"], second_atlas["region_ids"][0]],
        "second_edge": "top",
        "alignment": "center",
        "reverse": True,
        "offset": -13,
        "wrap": True,
        "unify_corners": True,
    }
    document = {
        "format": "formatomancer-texture-atlas-workspace-links",
        "version": 1, "workspace_id": workspace["id"],
        "links": [], "seams": [seam],
    }
    path = tmp_path / "workspace.links.json"
    write_workspace_links(path, document, workspace)
    assert read_workspace_seam_links(path, workspace) == [{
        **seam,
        "first": tuple(seam["first"]),
        "second": tuple(seam["second"]),
    }]
    assert read_workspace_links(path, workspace) == []

    legacy = dict(document)
    legacy.pop("seams")
    write_workspace_links(path, legacy, workspace)
    assert read_workspace_seam_links(path, workspace) == []

    malformed = dict(document, seams=[{**seam, "first_edge": "diagonal"}])
    with pytest.raises(ValueError, match="Invalid or duplicate"):
        write_workspace_links(path, malformed, workspace)

    stale = dict(document, seams=[{
        **seam, "second": [second_atlas["id"], str(uuid.uuid4())],
    }])
    with pytest.raises(ValueError, match="unknown region"):
        write_workspace_links(path, stale, workspace)


def test_workspace_layout_template_roundtrips_mapping_landmarks_and_link_state(
        tmp_path):
    source_path = tmp_path / "source.atlas.json"
    target_path = tmp_path / "target.atlas.json"
    _legacy_project(source_path, "/assets/source.png", [
        {"name": "Source", "x": 0, "y": 0, "width": 4, "height": 4},
    ])
    _legacy_project(target_path, "/assets/target.png", [
        {"name": "Target", "x": 4, "y": 0, "width": 4, "height": 4},
    ])
    workspace = migrate_legacy_projects([
        (source_path, "source.atlas.json"),
        (target_path, "target.atlas.json"),
    ])
    source_atlas, target_atlas = workspace["atlases"]
    source = [source_atlas["id"], source_atlas["region_ids"][0]]
    target = [target_atlas["id"], target_atlas["region_ids"][0]]
    template = {
        "format": "formatomancer-atlas-workspace-layout",
        "version": 1, "workspace_id": workspace["id"], "source": source,
        "targets": [{
            "region": target, "mirror": True,
            "landmarks": [[0.1, 0.0], [1.0, 0.1], [0.9, 1.0], [0.0, 0.9]],
        }],
        "mapping": {
            **MATERIAL_PRESET_DEFAULTS,
            "material_mapping": "perspective",
        },
    }
    path = tmp_path / "layout.atlas-layout.json"
    write_workspace_layout_template(path, template, workspace)
    loaded = read_workspace_layout_template(path, workspace)
    assert loaded["source"] == tuple(source)
    assert loaded["targets"] == [{
        "region": tuple(target), "mirror": True,
        "landmarks": [[0.1, 0.0], [1.0, 0.1], [0.9, 1.0], [0.0, 0.9]],
    }]
    assert loaded["mapping"]["material_mapping"] == "perspective"
    saved = path.read_bytes()
    with pytest.raises(ValueError, match="mismatched"):
        read_workspace_layout_template(
            path, dict(workspace, id=str(uuid.uuid4())),
        )
    with pytest.raises(ValueError, match="landmarks"):
        write_workspace_layout_template(path, {
            **template,
            "targets": [{
                **template["targets"][0],
                "landmarks": [[0, 0], [1.2, 0], [1, 1], [0, 1]],
            }],
        }, workspace)
    assert path.read_bytes() == saved


def test_workspace_layout_rebind_requires_complete_explicit_unique_region_map(
        tmp_path):
    source_path = tmp_path / "source.atlas.json"
    target_path = tmp_path / "target.atlas.json"
    _legacy_project(source_path, "/assets/source.png", [
        {"name": "Source", "x": 0, "y": 0, "width": 4, "height": 4},
    ])
    _legacy_project(target_path, "/assets/target.png", [
        {"name": "Target", "x": 4, "y": 0, "width": 4, "height": 4},
    ])
    workspace = migrate_legacy_projects([
        (source_path, "source.atlas.json"),
        (target_path, "target.atlas.json"),
    ])
    source_atlas, target_atlas = workspace["atlases"]
    template = {
        "format": "formatomancer-atlas-workspace-layout",
        "version": 1, "workspace_id": workspace["id"],
        "source": [source_atlas["id"], source_atlas["region_ids"][0]],
        "targets": [{
            "region": [target_atlas["id"], target_atlas["region_ids"][0]],
            "mirror": True, "landmarks": [[0, 0], [1, 0], [1, 1], [0, 1]],
        }],
        "mapping": {
            **MATERIAL_PRESET_DEFAULTS, "material_mapping": "perspective",
        },
    }
    path = tmp_path / "template.atlas-layout.json"
    write_workspace_layout_template(path, template, workspace)
    document, normalized = read_workspace_layout_template_for_rebinding(path)
    refs = {normalized["source"], normalized["targets"][0]["region"]}

    destination = migrate_legacy_projects([
        (source_path, "source.atlas.json"),
        (target_path, "target.atlas.json"),
    ])
    destination["id"] = str(uuid.uuid4())
    source_new, target_new = destination["atlases"]
    mapping = {
        normalized["source"]: (source_new["id"], source_new["region_ids"][0]),
        normalized["targets"][0]["region"]: (
            target_new["id"], target_new["region_ids"][0],
        ),
    }
    assert set(mapping) == refs
    rebound = rebind_workspace_layout_template(
        document, destination, mapping,
    )
    assert rebound["workspace_id"] == destination["id"]
    assert rebound["source"] == list(mapping[normalized["source"]])
    assert rebound["targets"][0]["region"] == list(
        mapping[normalized["targets"][0]["region"]]
    )
    assert rebound["targets"][0]["mirror"] is True

    with pytest.raises(ValueError, match="every referenced region"):
        rebind_workspace_layout_template(
            document, destination, {normalized["source"]: mapping[normalized["source"]]},
        )
    with pytest.raises(ValueError, match="unique destination"):
        rebind_workspace_layout_template(
            document, destination,
            {ref: mapping[normalized["source"]] for ref in refs},
        )


def test_migration_builds_deterministic_multifile_manifest_without_rewriting(tmp_path):
    atlas_dir = tmp_path / "atlases"
    atlas_dir.mkdir()
    first = atlas_dir / "first.atlas.json"
    second = atlas_dir / "second.atlas.json"
    regions_a = [
        {"name": "Body", "x": 1, "y": 2, "width": 8, "height": 9},
        {"name": "Eye", "x": 12, "y": 3, "width": 4, "height": 5},
    ]
    regions_b = [{"name": "Trim", "x": 5, "y": 6, "width": 3, "height": 4}]
    first_bytes = _legacy_project(first, "/assets/first.png", regions_a)
    second_bytes = _legacy_project(second, "/assets/second.png", regions_b)
    inputs = [(first, "atlases/first.atlas.json"),
              (second, "atlases/second.atlas.json")]

    workspace = migrate_legacy_projects(inputs)
    repeated = migrate_legacy_projects(inputs)

    assert workspace == repeated
    assert workspace["format"] == FORMAT
    assert workspace["version"] == VERSION
    assert len(workspace["atlases"]) == 2
    assert workspace["atlases"][0]["project"] == "atlases/first.atlas.json"
    assert len(workspace["atlases"][0]["region_ids"]) == len(regions_a)
    assert len(set(workspace["atlases"][0]["region_ids"])) == len(regions_a)
    assert len(workspace["atlases"][0]["region_signatures"]) == len(regions_a)
    assert first.read_bytes() == first_bytes
    assert second.read_bytes() == second_bytes

    manifest = tmp_path / "workspace.atlas-workspace.json"
    write_workspace(manifest, workspace)
    loaded = read_workspace(manifest)
    assert loaded == workspace
    assert resolve_region_ids(manifest, loaded["atlases"][0]["id"]) == list(zip(
        loaded["atlases"][0]["region_ids"], regions_a,
    ))
    assert all(str(uuid.UUID(atlas["id"])) == atlas["id"]
               for atlas in loaded["atlases"])


def test_migration_rejects_bad_legacy_projects_and_unsafe_references(tmp_path):
    project = tmp_path / "old.atlas.json"
    _legacy_project(project, "/assets/old.png", [
        {"name": "A", "x": 0, "y": 0, "width": 4, "height": 4},
    ])
    with pytest.raises(ValueError, match="stay within"):
        migrate_legacy_projects([(project, "../outside.atlas.json")])
    with pytest.raises(ValueError, match="stay within"):
        migrate_legacy_projects([(project, "C:/outside.atlas.json")])

    payload = json.loads(project.read_text())
    payload["version"] = 2
    project.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="v1"):
        migrate_legacy_projects([(project, "old.atlas.json")])


def test_region_id_resolution_rejects_reordering_and_definition_changes(tmp_path):
    project = tmp_path / "atlas.json"
    original_regions = [
        {"name": "First", "x": 0, "y": 0, "width": 4, "height": 4},
        {"name": "Second", "x": 8, "y": 0, "width": 4, "height": 4},
    ]
    _legacy_project(project, "/assets/atlas.png", original_regions)
    workspace_path = tmp_path / "workspace.json"
    workspace = migrate_legacy_projects([(project, "atlas.json")])
    write_workspace(workspace_path, workspace)
    atlas_id = workspace["atlases"][0]["id"]

    reordered = list(reversed(original_regions))
    save_project(project, "/assets/atlas.png", (32, 24), reordered)
    with pytest.raises(ValueError, match="refusing index-based ID rebinding"):
        resolve_region_ids(workspace_path, atlas_id)

    edited = [dict(region) for region in original_regions]
    edited[0]["name"] = "Renamed"
    save_project(project, "/assets/atlas.png", (32, 24), edited)
    with pytest.raises(ValueError, match="refusing index-based ID rebinding"):
        resolve_region_ids(workspace_path, atlas_id)


@pytest.mark.parametrize("change", ["source", "size"])
def test_region_id_resolution_rejects_different_atlas_with_identical_regions(
        tmp_path, change):
    project = tmp_path / "atlas.json"
    regions = [
        {"name": "First", "x": 0, "y": 0, "width": 4, "height": 4},
        {"name": "Second", "x": 8, "y": 0, "width": 4, "height": 4},
    ]
    _legacy_project(project, "/assets/original.png", regions)
    workspace_path = tmp_path / "workspace.json"
    workspace = migrate_legacy_projects([(project, "atlas.json")])
    write_workspace(workspace_path, workspace)
    atlas_id = workspace["atlases"][0]["id"]

    source = "/assets/replacement.png" if change == "source" else "/assets/original.png"
    size = (40, 30) if change == "size" else (32, 24)
    save_project(project, source, size, regions)
    with pytest.raises(ValueError, match="source identity"):
        resolve_region_ids(workspace_path, atlas_id)


def test_reconcile_relocation_and_region_changes_uses_only_explicit_mappings(tmp_path):
    old_dir = tmp_path / "old"
    new_dir = tmp_path / "relocated"
    old_dir.mkdir()
    new_dir.mkdir()
    old_project = old_dir / "atlas.json"
    old_regions = [
        {"name": "First", "x": 0, "y": 0, "width": 4, "height": 4},
        {"name": "Second", "x": 8, "y": 0, "width": 4, "height": 4},
    ]
    _legacy_project(old_project, "/assets/original.png", old_regions)
    workspace_path = tmp_path / "workspace.json"
    workspace = migrate_legacy_projects([(old_project, "old/atlas.json")])
    write_workspace(workspace_path, workspace)
    old_entry = workspace["atlases"][0]
    original_id = old_entry["id"]
    first_id, second_id = old_entry["region_ids"]
    original_identity = old_entry["source_identity"]
    original_signatures = list(old_entry["region_signatures"])

    replacement_regions = [
        old_regions[1],
        {"name": "New", "x": 16, "y": 1, "width": 5, "height": 5},
        {"name": "First edited", "x": 1, "y": 0, "width": 4, "height": 4},
    ]
    replacement = new_dir / "atlas.json"
    _legacy_project(replacement, "/assets/relocated.png", replacement_regions)
    updated = reconcile_atlas(
        workspace_path,
        original_id,
        replacement,
        "relocated/atlas.json",
        {first_id: 2, second_id: 0},
    )

    entry = updated["atlases"][0]
    assert entry["id"] == original_id
    assert entry["project"] == "relocated/atlas.json"
    assert entry["source_identity"] != original_identity
    assert entry["region_signatures"] != original_signatures
    assert entry["region_ids"][0] == second_id
    assert entry["region_ids"][2] == first_id
    assert entry["region_ids"][1] not in {first_id, second_id}
    assert len(set(entry["region_ids"])) == 3
    assert resolve_region_ids(workspace_path, original_id) == list(zip(
        entry["region_ids"], replacement_regions,
    ))


@pytest.mark.parametrize("mapping", [
    lambda ids: {ids[0]: 0, ids[1]: 0},
    lambda ids: {str(uuid.uuid4()): 0},
    lambda ids: {ids[0]: True},
    lambda ids: {ids[0]: 2},
])
def test_reconcile_rejects_bad_mapping_without_changing_manifest(tmp_path, mapping):
    project_dir = tmp_path / "atlases"
    project_dir.mkdir()
    old_project = project_dir / "old.json"
    regions = [
        {"name": "One", "x": 0, "y": 0, "width": 4, "height": 4},
        {"name": "Two", "x": 8, "y": 0, "width": 4, "height": 4},
    ]
    _legacy_project(old_project, "/assets/old.png", regions)
    replacement = project_dir / "new.json"
    _legacy_project(replacement, "/assets/new.png", regions)
    workspace_path = tmp_path / "workspace.json"
    workspace = migrate_legacy_projects([(old_project, "atlases/old.json")])
    write_workspace(workspace_path, workspace)
    before = workspace_path.read_bytes()
    entry = workspace["atlases"][0]

    with pytest.raises(ValueError):
        reconcile_atlas(
            workspace_path, entry["id"], replacement,
            "atlases/new.json", mapping(entry["region_ids"]),
        )

    assert workspace_path.read_bytes() == before


def test_reconcile_rejects_unsafe_reference_without_changing_manifest(tmp_path):
    old_project = tmp_path / "old.json"
    replacement = tmp_path / "replacement.json"
    regions = [{"name": "One", "x": 0, "y": 0, "width": 4, "height": 4}]
    _legacy_project(old_project, "/assets/old.png", regions)
    _legacy_project(replacement, "/assets/new.png", regions)
    workspace_path = tmp_path / "workspace.json"
    workspace = migrate_legacy_projects([(old_project, "old.json")])
    write_workspace(workspace_path, workspace)
    before = workspace_path.read_bytes()
    entry = workspace["atlases"][0]

    with pytest.raises(ValueError, match="stay within"):
        reconcile_atlas(
            workspace_path, entry["id"], replacement,
            "../escape.json", {},
        )

    assert workspace_path.read_bytes() == before


def test_migration_enforces_atlas_limit_before_reading_the_next_project(monkeypatch):
    read_project = Mock(return_value={
        "source": "atlas.png",
        "size": [32, 24],
        "regions": [],
    })
    monkeypatch.setattr(
        "src.core.texture_atlas_workspace._read_legacy_project", read_project,
    )
    projects = (
        (f"atlas-{index}.json", f"atlas-{index}.json")
        for index in range(4097)
    )

    with pytest.raises(ValueError, match="atlas-count"):
        migrate_legacy_projects(projects)

    assert read_project.call_count == 4096


def test_workspace_validation_rejects_duplicate_ids_and_noncanonical_versions():
    atlas_id = str(uuid.uuid4())
    region_id = str(uuid.uuid4())
    document = {
        "format": FORMAT,
        "version": VERSION,
        "id": str(uuid.uuid4()),
        "atlases": [
            {"id": atlas_id, "project": "one.atlas.json",
             "source_identity": "0" * 64,
             "region_ids": [region_id], "region_signatures": ["0" * 64]},
            {"id": atlas_id, "project": "two.atlas.json", "region_ids": [],
             "source_identity": "0" * 64, "region_signatures": []},
        ],
    }
    with pytest.raises(ValueError, match="duplicate workspace atlas"):
        validate_workspace(document)

    document["atlases"][1]["id"] = str(uuid.uuid4())
    document["atlases"][1]["region_ids"] = [region_id]
    document["atlases"][1]["region_signatures"] = ["0" * 64]
    with pytest.raises(ValueError, match="duplicate workspace region"):
        validate_workspace(document)

    document["version"] = True
    with pytest.raises(ValueError, match="format/version"):
        validate_workspace(document)


def test_workspace_reader_rejects_ambiguous_json(tmp_path):
    manifest = tmp_path / "workspace.json"
    manifest.write_text(
        '{"format":"formatomancer-texture-atlas-workspace",'
        '"format":"formatomancer-texture-atlas-workspace",'
        '"version":1,"id":"00000000-0000-0000-0000-000000000000","atlases":[]}'
    )
    with pytest.raises(ValueError, match="Duplicate workspace field"):
        read_workspace(manifest)


def test_workspace_history_round_trips_transactions_and_pending_recovery(tmp_path):
    workspace = tmp_path / "workspace.atlas-workspace.json"
    first = tmp_path / "first.atlas.json"
    second = tmp_path / "second.atlas.json"
    transaction = {
        "before_manifest": b"manifest-before",
        "after_manifest": b"manifest-after",
        "before_projects": {first: b"first-before", second: b"second-before"},
        "after_projects": {first: b"first-after", second: b"second-after"},
    }
    history_path = tmp_path / "workspace.history.json"
    write_history(history_path, str(uuid.uuid4()), [transaction], 1, transaction)
    # The matching workspace ID is intentionally read from the stored document.
    document = json.loads(history_path.read_text())
    loaded = read_history(
        history_path, tmp_path, document["workspace_id"],
    )
    assert loaded["index"] == 1
    assert loaded["transactions"] == [transaction]
    assert loaded["pending"] == transaction


@pytest.mark.parametrize("reference", ["", "../outside.json", "/outside.json", "a/../b"])
def test_workspace_history_rejects_unsafe_project_references(tmp_path, reference):
    history_path = tmp_path / "workspace.history.json"
    document = {
        "format": "formatomancer-texture-atlas-workspace-history",
        "version": 1,
        "workspace_id": str(uuid.uuid4()),
        "index": 1,
        "transactions": [{
            "before_manifest": "bWFuaWZlc3Q=",
            "after_manifest": "bWFuaWZlc3Q=",
            "projects": {
                reference: {"before": "cHJvamVjdA==", "after": "cHJvamVjdA=="}
            },
        }],
        "pending": None,
    }
    history_path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="reference|escapes"):
        read_history(history_path, tmp_path, document["workspace_id"])


def test_workspace_history_rejects_mismatched_workspace_identity(tmp_path):
    history_path = tmp_path / "workspace.history.json"
    workspace_id = str(uuid.uuid4())
    write_history(history_path, workspace_id, [], 0)
    with pytest.raises(ValueError, match="does not match"):
        read_history(history_path, tmp_path, str(uuid.uuid4()))
