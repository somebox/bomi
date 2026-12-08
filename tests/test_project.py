"""Tests for project management: init, selections, BOM."""

import pytest
import yaml

from bomi.project import (
    Project,
    Selection,
    add_selection,
    find_selection,
    init_project,
    load_project,
    relabel_selection,
    remove_selection,
    resolve_bom,
    save_project,
)


class TestInitProject:
    def test_creates_project_yaml(self, tmp_path):
        project = init_project(tmp_path, name="test-board", description="A test")
        yaml_path = tmp_path / ".bomi" / "project.yaml"
        assert yaml_path.exists()
        data = yaml.safe_load(yaml_path.read_text())
        assert data["name"] == "test-board"
        assert data["description"] == "A test"
        assert data["selections"] == []

    def test_sets_created_date(self, tmp_path):
        project = init_project(tmp_path, name="test")
        assert project.created  # non-empty date string

    def test_returns_project(self, tmp_path):
        project = init_project(tmp_path, name="test")
        assert project.name == "test"
        assert project.path == tmp_path

    def test_does_not_create_bundled_guide(self, tmp_path):
        init_project(tmp_path, name="test")
        assert not (tmp_path / "docs" / "jlcpcb-tool-guide.md").exists()

    def test_gitignore_rule_in_project_outside_git(self, tmp_path):
        init_project(tmp_path, name="test")
        assert "docs/datasheets/*.pdf" in (tmp_path / ".gitignore").read_text().splitlines()

    def test_gitignore_rule_at_git_root(self, tmp_path):
        (tmp_path / ".git").mkdir()
        board = tmp_path / "boards" / "a"
        board.mkdir(parents=True)
        init_project(board, name="a")
        assert not (board / ".gitignore").exists()
        assert "boards/a/docs/datasheets/*.pdf" in (tmp_path / ".gitignore").read_text().splitlines()
        init_project(tmp_path / "boards" / "b", name="b", datasheet_dir="../../docs/datasheets")
        init_project(tmp_path / "boards" / "c", name="c", datasheet_dir="../../docs/datasheets")
        rules = (tmp_path / ".gitignore").read_text().splitlines()
        assert rules.count("docs/datasheets/*.pdf") == 1

    def test_zero_value_and_notes_survive_loading(self, tmp_path):
        project = init_project(tmp_path, name="t")
        yaml_path = tmp_path / ".bomi" / "project.yaml"
        data = yaml.safe_load(yaml_path.read_text())
        data["selections"] = [{"ref": "R1", "lcsc": "C17168", "quantity": 1, "value": 0, "notes": 0}]
        yaml_path.write_text(yaml.safe_dump(data))
        sel = load_project(tmp_path).selections[0]
        assert (sel.value, sel.notes) == ("0", "0")
        save_project(load_project(tmp_path))
        assert yaml.safe_load(yaml_path.read_text())["selections"][0]["value"] == "0"

    def test_datasheet_dir_round_trip(self, tmp_path):
        init_project(tmp_path / "b", name="b", datasheet_dir="../docs/ds")
        loaded = load_project(tmp_path / "b")
        assert loaded.datasheet_dir == "../docs/ds"
        assert loaded.datasheet_path() == (tmp_path / "docs" / "ds").resolve()


class TestLoadSaveProject:
    def test_round_trip(self, tmp_path):
        original = init_project(tmp_path, name="roundtrip", description="desc")
        loaded = load_project(tmp_path)
        assert loaded.name == "roundtrip"
        assert loaded.description == "desc"
        assert loaded.selections == []

    def test_load_nonexistent(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            load_project(tmp_path)

    def test_save_with_selections(self, tmp_path):
        project = init_project(tmp_path, name="test")
        project.selections.append(
            Selection(ref="R1", lcsc="C8287", quantity=2, notes="pullup")
        )
        save_project(project)

        loaded = load_project(tmp_path)
        assert len(loaded.selections) == 1
        sel = loaded.selections[0]
        assert sel.ref == "R1"
        assert sel.lcsc == "C8287"
        assert sel.quantity == 2
        assert sel.notes == "pullup"


class TestAddSelection:
    def test_add(self, tmp_path):
        project = init_project(tmp_path, name="test")
        sel = add_selection(project, lcsc="C8287", ref="R1", quantity=2, notes="10k")
        assert sel.ref == "R1"
        assert sel.lcsc == "C8287"
        assert len(project.selections) == 1

        # Persisted to disk
        loaded = load_project(tmp_path)
        assert len(loaded.selections) == 1

    def test_duplicate_ref_rejected(self, tmp_path):
        project = init_project(tmp_path, name="test")
        add_selection(project, lcsc="C8287", ref="R1")
        with pytest.raises(ValueError, match="already exists"):
            add_selection(project, lcsc="C9999", ref="R1")

    def test_multiple_selections_sorted(self, tmp_path):
        project = init_project(tmp_path, name="test")
        add_selection(project, lcsc="C1111", ref="U1")
        add_selection(project, lcsc="C2222", ref="C1")
        add_selection(project, lcsc="C3333", ref="R1")

        loaded = load_project(tmp_path)
        refs = [s.ref for s in loaded.selections]
        assert refs == ["C1", "R1", "U1"]

    def test_add_range_canonical(self, tmp_path):
        project = init_project(tmp_path, name="test")
        sel = add_selection(project, lcsc="C1234", ref="u2-u4", quantity=3)
        assert sel.ref == "U2-U4"

    def test_add_range_quantity_must_match(self, tmp_path):
        project = init_project(tmp_path, name="test")
        with pytest.raises(ValueError, match="must be 3"):
            add_selection(project, lcsc="C1234", ref="U2-U4", quantity=1)

    def test_add_invalid_range_rejected(self, tmp_path):
        project = init_project(tmp_path, name="test")
        with pytest.raises(ValueError, match="Invalid reference designator"):
            add_selection(project, lcsc="C1234", ref="U2-4", quantity=3)

    def test_add_mixed_prefix_range_rejected(self, tmp_path):
        project = init_project(tmp_path, name="test")
        with pytest.raises(ValueError, match="one prefix"):
            add_selection(project, lcsc="C1234", ref="U2-R4", quantity=3)

    def test_add_overlapping_range_rejected(self, tmp_path):
        project = init_project(tmp_path, name="test")
        add_selection(project, lcsc="C1234", ref="U2-U4", quantity=3)
        with pytest.raises(ValueError, match="overlaps existing U2-U4"):
            add_selection(project, lcsc="C9999", ref="U3")


class TestRemoveSelection:
    def test_remove(self, tmp_path):
        project = init_project(tmp_path, name="test")
        add_selection(project, lcsc="C8287", ref="R1")
        removed = remove_selection(project, "R1")
        assert removed.lcsc == "C8287"
        assert len(project.selections) == 0

    def test_remove_nonexistent(self, tmp_path):
        project = init_project(tmp_path, name="test")
        with pytest.raises(ValueError, match="not found"):
            remove_selection(project, "R99")

    def test_remove_range(self, tmp_path):
        project = init_project(tmp_path, name="test")
        add_selection(project, lcsc="C8287", ref="U2-U4", quantity=3)
        removed = remove_selection(project, "u2-u4")
        assert removed.ref == "U2-U4"


class TestRelabelSelection:
    def test_relabel(self, tmp_path):
        project = init_project(tmp_path, name="test")
        add_selection(project, lcsc="C8287", ref="R1")
        sel = relabel_selection(project, "R1", "R2")
        assert sel.ref == "R2"

        loaded = load_project(tmp_path)
        assert loaded.selections[0].ref == "R2"

    def test_relabel_conflict(self, tmp_path):
        project = init_project(tmp_path, name="test")
        add_selection(project, lcsc="C8287", ref="R1")
        add_selection(project, lcsc="C9999", ref="R2")
        with pytest.raises(ValueError, match="overlaps existing"):
            relabel_selection(project, "R1", "R2")

    def test_relabel_nonexistent(self, tmp_path):
        project = init_project(tmp_path, name="test")
        with pytest.raises(ValueError, match="not found"):
            relabel_selection(project, "R99", "R100")

    def test_relabel_range(self, tmp_path):
        project = init_project(tmp_path, name="test")
        add_selection(project, lcsc="C8287", ref="U2-U4", quantity=3)
        sel = relabel_selection(project, "U2-U4", "U5-U7")
        assert sel.ref == "U5-U7"

    def test_relabel_range_quantity_mismatch(self, tmp_path):
        project = init_project(tmp_path, name="test")
        add_selection(project, lcsc="C8287", ref="U2-U4", quantity=3)
        with pytest.raises(ValueError, match="must be 2"):
            relabel_selection(project, "U2-U4", "U3-U4")

    def test_relabel_range_overlap(self, tmp_path):
        project = init_project(tmp_path, name="test")
        add_selection(project, lcsc="C8287", ref="U2-U4", quantity=3)
        add_selection(project, lcsc="C9999", ref="U5")
        with pytest.raises(ValueError, match="overlaps existing U5"):
            relabel_selection(project, "U2-U4", "U3-U5")


class TestResolveBom:
    def test_resolve_tbd(self, tmp_path, monkeypatch):
        """TBD parts get a warning."""
        monkeypatch.setattr("bomi.project.get_db_path", lambda: tmp_path / "parts.db")
        project = init_project(tmp_path, name="test")
        project.selections.append(Selection(ref="R1", lcsc=None))
        save_project(project)

        entries = resolve_bom(project)
        assert len(entries) == 1
        assert "TBD" in entries[0]["warnings"][0]

    def test_resolve_uncached(self, tmp_path, monkeypatch):
        """Parts not in DB get a warning."""
        monkeypatch.setattr("bomi.project.get_db_path", lambda: tmp_path / "parts.db")
        project = init_project(tmp_path, name="test")
        add_selection(project, lcsc="C8287", ref="R1")

        entries = resolve_bom(project)
        assert entries[0]["warnings"][0] == "Not in local cache — run fetch"

    def test_resolve_cached(self, tmp_path, monkeypatch, sample_part):
        """Cached parts are included in BOM."""
        db_path = tmp_path / "parts.db"
        monkeypatch.setattr("bomi.project.get_db_path", lambda: db_path)

        from bomi.db import Database
        db = Database(db_path)
        db.upsert_part(sample_part)
        db.close()

        project = init_project(tmp_path, name="test")
        add_selection(project, lcsc="C8287", ref="R1")

        entries = resolve_bom(project)
        assert entries[0]["part"] is not None
        assert entries[0]["part"].lcsc_code == "C8287"


class TestFindSelection:
    def _project(self, tmp_path):
        project = init_project(tmp_path, name="t")
        project.selections = [
            Selection(ref="U603-U606", lcsc="C1"),
            Selection(ref="C301-C304", lcsc="C2"),
            Selection(ref="R1", lcsc="C3"),
        ]
        return project

    def test_exact_and_inside_range(self, tmp_path):
        project = self._project(tmp_path)
        assert find_selection(project, "R1").lcsc == "C3"
        assert find_selection(project, "U604").ref == "U603-U606"
        assert find_selection(project, "c302").ref == "C301-C304"
        assert find_selection(project, "U607") is None
        assert find_selection(project, "U603-U604") is None

    def test_deselect_inside_range_names_the_entry(self, tmp_path):
        project = self._project(tmp_path)
        save_project(project)
        with pytest.raises(ValueError, match="part of the entry U603-U606"):
            remove_selection(project, "U604")
