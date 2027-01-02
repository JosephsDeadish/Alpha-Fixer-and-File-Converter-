import pytest

from src.core.texture_atlas_anatomy import (
    BODY_LAYOUT_FORMAT, BODY_LAYOUT_VERSION, MAX_BODY_LAYOUT_BYTES,
    default_body_layout, load_body_layout_template, save_body_layout_template,
    validate_body_layout,
)


@pytest.mark.parametrize("kind", ["realistic", "stylized", "nonhuman"])
def test_starter_body_layouts_are_bounded_and_editable(kind):
    document = default_body_layout(kind)
    assert document["kind"] == kind
    assert document["landmarks"]
    assert len(document["landmarks"]) <= 32
    assert all(0 <= item["x"] <= 1 and 0 <= item["y"] <= 1
               for item in document["landmarks"])


def test_body_layout_template_roundtrip_and_normalizes_landmarks(tmp_path):
    document = default_body_layout("stylized")
    document["landmarks"][0]["x"] = 0.5125
    path = tmp_path / "body.atlas-body-layout.json"

    save_body_layout_template(path, document)

    restored = load_body_layout_template(path)
    assert restored["name"] == "Stylized character"
    assert restored["kind"] == "stylized"
    assert restored["landmarks"][0]["x"] == 0.5125


@pytest.mark.parametrize(
    "mutate",
    [
        lambda item: item.update(kind="unknown"),
        lambda item: item.update(name=" "),
        lambda item: item["landmarks"][0].update(x=True),
        lambda item: item["landmarks"][0].update(y=float("nan")),
        lambda item: item["landmarks"].append(
            dict(item["landmarks"][0], name=item["landmarks"][0]["name"].upper())
        ),
        lambda item: item.update(
            landmarks=item["landmarks"] + item["landmarks"][:16]
        ),
    ],
)
def test_invalid_body_layouts_are_rejected(mutate):
    document = default_body_layout("realistic")
    mutate(document)
    with pytest.raises(ValueError):
        validate_body_layout(document)


def test_body_layout_loader_rejects_duplicate_fields_and_oversized_files(tmp_path):
    duplicate = tmp_path / "duplicate.json"
    duplicate.write_text(
        '{"format":"formatomancer-atlas-body-layout",'
        '"format":"formatomancer-atlas-body-layout"}'
    )
    with pytest.raises(ValueError, match="Duplicate body-layout"):
        load_body_layout_template(duplicate)

    oversized = tmp_path / "large.json"
    oversized.write_bytes(b" " * (MAX_BODY_LAYOUT_BYTES + 1))
    with pytest.raises(ValueError, match="too large"):
        load_body_layout_template(oversized)


def test_body_layout_schema_identifies_versioned_portable_format():
    document = default_body_layout("nonhuman")
    assert document["format"] == BODY_LAYOUT_FORMAT
    assert document["version"] == BODY_LAYOUT_VERSION
    assert set(document) == {"format", "version", "name", "kind", "landmarks"}
