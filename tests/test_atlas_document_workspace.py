"""Existing workspace IDs remain valid when a member becomes tile-backed."""
from pathlib import Path
from unittest.mock import patch

import pytest

from src.core.atlas_document import TileDocument
from src.core.texture_atlas import load_project, save_project
from src.core.texture_atlas_workspace import (
    migrate_legacy_projects, reconcile_atlas, resolve_region_ids, write_workspace,
)


def test_workspace_resolves_and_reconciles_tiled_members_without_leaking(tmp_path):
    path = tmp_path / "member.atlas.json"
    regions = [dict(name="UV", x=0, y=0, width=16, height=24)]
    save_project(path, "/assets/source.png", (32, 32), regions)
    workspace = migrate_legacy_projects([(path, path.name)])
    manifest = tmp_path / "workspace.json"
    write_workspace(manifest, workspace)
    member = workspace["atlases"][0]
    region_id = member["region_ids"][0]
    with TileDocument((32, 32)) as document:
        save_project(path, "/assets/source.png", document.size, regions, working_image=document)
    loaded_paths = []

    def tracking(path):
        project = load_project(path)
        loaded_paths.append(project.tile_document.path)
        return project

    with patch("src.core.texture_atlas_workspace.texture_atlas.load_project", side_effect=tracking):
        assert resolve_region_ids(manifest, member["id"]) == [(region_id, regions[0])]
        reconciled = reconcile_atlas(manifest, member["id"], path, path.name, {region_id: 0})
    assert reconciled["atlases"][0]["region_ids"] == [region_id]
    assert all(not Path(path).exists() for path in loaded_paths)
    with pytest.raises(ValueError):
        migrate_legacy_projects([(path, path.name)])


def test_tiled_member_still_refuses_unacknowledged_region_changes(tmp_path):
    path = tmp_path / "member.atlas.json"
    regions = [dict(name="UV", x=0, y=0, width=16, height=24)]
    save_project(path, "/assets/source.png", (32, 32), regions)
    workspace = migrate_legacy_projects([(path, path.name)])
    manifest = tmp_path / "workspace.json"
    write_workspace(manifest, workspace)
    with TileDocument((32, 32)) as document:
        save_project(path, "/assets/source.png", document.size, [dict(regions[0], x=1)],
                     working_image=document)
    with pytest.raises(ValueError, match="definitions changed"):
        resolve_region_ids(manifest, workspace["atlases"][0]["id"])
