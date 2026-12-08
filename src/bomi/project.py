"""Project management: init, selections CRUD, BOM generation."""

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml

from .config import get_config, get_db_path
from .db import Database
from .refs import normalize_ref, parse_ref, ref_count, ref_sort_key, refs_overlap

# Stock below this is flagged in list/status (override with low_stock_threshold).
DEFAULT_LOW_STOCK_THRESHOLD = 1000


@dataclass
class Alternative:
    lcsc: str
    reason: str = ""


@dataclass
class Selection:
    ref: str
    lcsc: str | None = None
    quantity: int = 1
    notes: str = ""
    alternatives: list[Alternative] = field(default_factory=list)
    value: str = ""  # the EDA value (e.g. KiCad's Value field), refreshed on import


@dataclass
class Project:
    name: str
    description: str = ""
    created: str = ""
    selections: list[Selection] = field(default_factory=list)
    path: Path | None = None  # directory containing .bomi/
    datasheet_dir: str = ""  # where `bomi datasheet` writes, relative to path

    def datasheet_path(self) -> Path | None:
        """The project's datasheet directory, if it sets one."""
        if not (self.path and self.datasheet_dir):
            return None
        return (self.path / self.datasheet_dir).resolve()

    @property
    def project_yaml_path(self) -> Path | None:
        if self.path:
            return self.path / ".bomi" / "project.yaml"
        return None


def _selection_to_dict(sel: Selection) -> dict:
    d: dict = {"ref": sel.ref, "lcsc": sel.lcsc, "quantity": sel.quantity}
    if sel.value:
        d["value"] = sel.value
    if sel.notes:
        d["notes"] = sel.notes
    if sel.alternatives:
        d["alternatives"] = [
            {"lcsc": a.lcsc, "reason": a.reason} for a in sel.alternatives
        ]
    return d


def _selection_from_dict(d: dict) -> Selection:
    alts = [
        Alternative(lcsc=a["lcsc"], reason=a.get("reason", ""))
        for a in d.get("alternatives", [])
    ]
    raw_ref = d["ref"]
    try:
        canonical_ref = normalize_ref(raw_ref)
    except ValueError:
        canonical_ref = raw_ref

    return Selection(
        ref=canonical_ref,
        lcsc=d.get("lcsc"),
        quantity=d.get("quantity", 1),
        notes=_text(d.get("notes")),
        alternatives=alts,
        value=_text(d.get("value")),
    )


def _text(v) -> str:
    """A YAML scalar as text: missing/null is "", anything else (0 included) its string."""
    return "" if v is None else str(v)


def _ref_sort_key(ref: str) -> tuple:
    """Sort key for reference designators: alpha prefix, then numeric."""
    try:
        return ref_sort_key(ref)
    except ValueError:
        return (ref.upper(), 0, 0)


def _git_root(directory: Path) -> Path | None:
    for parent in [directory, *directory.parents]:
        if (parent / ".git").exists():
            return parent
    return None


def _add_datasheet_ignore_rule(directory: Path, datasheet_dir: Path) -> None:
    """Keep downloaded datasheet PDFs out of git.

    The rule goes in the .gitignore at the root of the git repository holding the
    project (or the project's own when it is not in one), with the datasheet
    directory written relative to that .gitignore. A datasheet directory outside
    that tree gets no rule.
    """
    root = _git_root(directory) or directory
    try:
        rel = datasheet_dir.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return
    rule = f"{rel}/*.pdf"
    gitignore_path = root / ".gitignore"
    if gitignore_path.exists() and rule in gitignore_path.read_text(encoding="utf-8").splitlines():
        return
    with open(gitignore_path, "a", encoding="utf-8") as f:
        f.write(
            "\n# Datasheet PDFs are large — regenerate with: bomi datasheet CXXXXX --pdf\n"
            f"{rule}\n"
            f"{rel}/*.PDF\n"
        )


def init_project(directory: Path, name: str, description: str = "",
                 datasheet_dir: str = "") -> Project:
    """Create .bomi/project.yaml for a project.

    ``datasheet_dir`` (relative to ``directory``, may use ``..``) sets where
    ``bomi datasheet`` writes for this project; the default is docs/datasheets.
    """
    (directory / ".bomi").mkdir(parents=True, exist_ok=True)

    project = Project(
        name=name,
        description=description,
        created=date.today().isoformat(),
        selections=[],
        path=directory,
        datasheet_dir=datasheet_dir,
    )
    save_project(project)
    _add_datasheet_ignore_rule(directory, project.datasheet_path() or directory / "docs" / "datasheets")
    return project


def load_project(project_dir: Path) -> Project:
    """Load project from .bomi/project.yaml."""
    yaml_path = project_dir / ".bomi" / "project.yaml"
    if not yaml_path.exists():
        raise FileNotFoundError(f"No project.yaml at {yaml_path}")

    with open(yaml_path) as f:
        data = yaml.safe_load(f) or {}

    selections = [_selection_from_dict(s) for s in data.get("selections", [])]

    return Project(
        name=data.get("name", ""),
        description=data.get("description", ""),
        created=data.get("created", ""),
        selections=selections,
        path=project_dir,
        datasheet_dir=str(data.get("datasheet_dir", "") or ""),
    )


def save_project(project: Project):
    """Write project to .bomi/project.yaml."""
    if not project.path:
        raise ValueError("Project has no path set")

    # Sort selections by ref for clean diffs
    project.selections.sort(key=lambda s: _ref_sort_key(s.ref))

    data: dict = {"name": project.name}
    if project.description:
        data["description"] = project.description
    if project.created:
        data["created"] = project.created
    if project.datasheet_dir:
        data["datasheet_dir"] = project.datasheet_dir

    if project.selections:
        data["selections"] = [_selection_to_dict(s) for s in project.selections]
    else:
        data["selections"] = []

    yaml_path = project.path / ".bomi" / "project.yaml"
    yaml_path.parent.mkdir(parents=True, exist_ok=True)
    with open(yaml_path, "w") as f:
        yaml.dump(data, f, default_flow_style=False, sort_keys=False, allow_unicode=True)


def add_selection(
    project: Project,
    lcsc: str,
    ref: str,
    quantity: int = 1,
    notes: str = "",
) -> Selection:
    """Add a component selection to the project BOM."""
    canonical_ref = normalize_ref(ref)
    if quantity < 1:
        raise ValueError("Quantity must be >= 1")

    expected_qty = ref_count(canonical_ref)
    if expected_qty > 1 and quantity != expected_qty:
        raise ValueError(
            f"Quantity for range {canonical_ref} must be {expected_qty}, got {quantity}"
        )

    # Check overlap against existing refs/ranges.
    for existing in project.selections:
        if existing.ref == canonical_ref:
            raise ValueError(
                f"Reference {canonical_ref} already exists (LCSC: {existing.lcsc})"
            )
        if refs_overlap(existing.ref, canonical_ref):
            raise ValueError(
                f"Reference {canonical_ref} overlaps existing {existing.ref} (LCSC: {existing.lcsc})"
            )

    sel = Selection(ref=canonical_ref, lcsc=lcsc, quantity=quantity, notes=notes)
    project.selections.append(sel)
    save_project(project)
    return sel


def find_selection(project: Project, ref: str) -> Selection | None:
    """The selection whose reference is ``ref`` or whose range contains it.

    ``U604`` finds an entry stored as ``U603-U606``. Raises ValueError if ``ref``
    is not a designator.
    """
    spec = parse_ref(ref)
    canonical = spec.canonical()
    for sel in project.selections:
        if sel.ref == canonical:
            return sel
    if spec.is_range:
        return None
    for sel in project.selections:
        try:
            other = parse_ref(sel.ref)
        except ValueError:
            continue
        if other.prefix == spec.prefix and other.start <= spec.start <= other.end:
            return sel
    return None


def _not_found(project: Project, canonical_ref: str) -> ValueError:
    """A 'not found' error that names the range holding the reference, if any."""
    holder = find_selection(project, canonical_ref)
    if holder is not None:
        return ValueError(
            f"Reference {canonical_ref} is part of the entry {holder.ref}; "
            f"use {holder.ref} (the whole entry)"
        )
    return ValueError(f"Reference {canonical_ref} not found in BOM")


def remove_selection(project: Project, ref: str) -> Selection:
    """Remove a selection by reference designator."""
    canonical_ref = normalize_ref(ref)
    for i, sel in enumerate(project.selections):
        if sel.ref == canonical_ref:
            removed = project.selections.pop(i)
            save_project(project)
            return removed
    raise _not_found(project, canonical_ref)


def relabel_selection(project: Project, old_ref: str, new_ref: str) -> Selection:
    """Rename a reference designator."""
    canonical_old = normalize_ref(old_ref)
    canonical_new = normalize_ref(new_ref)

    for sel in project.selections:
        if sel.ref == canonical_old:
            expected_qty = ref_count(canonical_new)
            if expected_qty > 1 and sel.quantity != expected_qty:
                raise ValueError(
                    f"Quantity for range {canonical_new} must be {expected_qty}, got {sel.quantity}"
                )

            # Check new ref doesn't overlap other selections.
            for existing in project.selections:
                if existing is sel:
                    continue
                if refs_overlap(existing.ref, canonical_new):
                    raise ValueError(
                        f"Reference {canonical_new} overlaps existing {existing.ref}"
                    )

            sel.ref = canonical_new
            save_project(project)
            return sel
    raise _not_found(project, canonical_old)


def low_stock_threshold() -> int:
    """Stock level below which a part is flagged (config/env low_stock_threshold)."""
    raw = get_config("low_stock_threshold", DEFAULT_LOW_STOCK_THRESHOLD)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return DEFAULT_LOW_STOCK_THRESHOLD


def resolve_bom(project: Project, unconfirmed: dict[str, str] | None = None) -> list[dict]:
    """Resolve BOM: enrich selections with cached part data from global DB.

    Returns list of dicts with selection info + part data merged.
    ``unconfirmed`` maps LCSC codes a refresh could not confirm to the reason,
    which is added to their entries' warnings.
    """
    threshold = low_stock_threshold()
    unconfirmed = unconfirmed or {}
    # Stock is checked against the board's whole demand for a part, across its entries.
    demand: dict[str, int] = {}
    for sel in project.selections:
        if sel.lcsc:
            demand[sel.lcsc] = demand.get(sel.lcsc, 0) + sel.quantity
    with Database(get_db_path()) as db:
        results = []
        for sel in project.selections:
            entry = {
                "ref": sel.ref,
                "lcsc": sel.lcsc,
                "quantity": sel.quantity,
                "value": sel.value,
                "notes": sel.notes,
                "part": None,
                "warnings": [],
            }

            if sel.lcsc:
                part = db.get_part(sel.lcsc)
                if part:
                    entry["part"] = part
                    need = demand[sel.lcsc]
                    if part.stock < need:
                        entry["warnings"].append(
                            f"Stock {part.stock:,} is below the {need:,} this board needs"
                            + (" (all entries with this part)" if need > sel.quantity else "")
                        )
                    elif part.stock < threshold:
                        entry["warnings"].append(f"Low stock: {part.stock:,} (< {threshold:,})")
                else:
                    entry["warnings"].append("Not in local cache — run fetch")
                if sel.lcsc in unconfirmed:
                    entry["warnings"].append(unconfirmed[sel.lcsc])
            else:
                entry["warnings"].append("TBD — no part selected")

            results.append(entry)
        return results


@dataclass
class ImportPlan:
    """What importing a set of rows would do to a project's selections."""

    added: list[Selection] = field(default_factory=list)
    updated: list[tuple[Selection, Selection]] = field(default_factory=list)  # (before, after)
    unchanged: list[Selection] = field(default_factory=list)
    conflicts: list[tuple[Selection, Selection]] = field(default_factory=list)  # (imported, existing)
    stale: list[Selection] = field(default_factory=list)  # existing refs not in the import
    # Entries from before bomi kept the value apart from the notes, whose notes
    # differ from the imported value: (selection after import, its notes).
    notes_to_check: list[tuple[Selection, str]] = field(default_factory=list)
    # Entries whose stored value the import changes: (ref, old value, new value).
    values_changed: list[tuple[str, str, str]] = field(default_factory=list)
    replace: bool = False

    @property
    def changes(self) -> int:
        removed = len(self.stale) if self.replace else 0
        return len(self.added) + len(self.updated) + removed


def _overlaps(a: str, b: str) -> bool:
    """refs_overlap that tolerates hand-written refs bomi can't parse (they only match themselves)."""
    try:
        return refs_overlap(a, b)
    except ValueError:
        return a == b


def _merge_existing(current: Selection, new: Selection) -> tuple[Selection, str | None]:
    """The entry an import leaves for ``current``, and notes worth checking (or None).

    The imported part, quantity and value win; hand-written notes and alternatives
    stay. Entries written before bomi kept the value in its own field held it in
    the notes: when those notes equal the imported value they move to the value,
    and when they differ they are kept and returned for the user to check.
    """
    notes = current.notes
    check = None
    if not current.value and notes:
        if notes == new.value:
            notes = ""
        elif new.value:
            check = notes
    after = Selection(ref=current.ref, lcsc=new.lcsc, quantity=new.quantity, notes=notes,
                      alternatives=current.alternatives, value=new.value)
    return after, check


def plan_import(project: Project, rows, replace: bool = False) -> ImportPlan:
    """Plan merging imported rows (objects with ref, lcsc, quantity, value) into a project.

    Default (merge): new refs are added, refs that already exist with the same
    extent are updated in place (the imported value replaces the old one; notes
    and alternatives kept), and imported refs that only partly overlap an existing
    entry are reported as conflicts and skipped. Existing entries the import does
    not mention are reported as stale and kept.

    With ``replace``: the BOM becomes exactly the imported rows. Notes and
    alternatives carry over for refs whose extent is unchanged; conflicts cannot
    occur and stale entries are removed.

    An entry counts as updated when its part or quantity changes; a changed value
    is listed in ``values_changed``, and old notes that may hold a stale value in
    ``notes_to_check``.
    """
    plan = ImportPlan(replace=replace)
    existing_by_ref = {s.ref: s for s in project.selections}
    imported_refs: list[str] = []

    for row in rows:
        ref = normalize_ref(row.ref)
        imported_refs.append(ref)
        new = Selection(ref=ref, lcsc=row.lcsc, quantity=row.quantity, value=row.value or "")
        current = existing_by_ref.get(ref)
        if current is not None:
            after, check = _merge_existing(current, new)
            if check is not None:
                plan.notes_to_check.append((after, check))
            if current.value and current.value != after.value:
                plan.values_changed.append((ref, current.value, after.value))
            if current.lcsc == new.lcsc and current.quantity == new.quantity:
                plan.unchanged.append(after)
            else:
                plan.updated.append((current, after))
            continue
        clash = next((s for s in project.selections if _overlaps(s.ref, ref)), None)
        if clash is not None and not replace:
            plan.conflicts.append((new, clash))
            continue
        plan.added.append(new)

    for sel in project.selections:
        if not any(_overlaps(sel.ref, r) for r in imported_refs) or (
            replace and sel.ref not in imported_refs
        ):
            plan.stale.append(sel)
    return plan


def apply_import(project: Project, plan: ImportPlan) -> None:
    """Write an ImportPlan to the project file."""
    if plan.replace:
        project.selections = (
            list(plan.unchanged) + [after for _, after in plan.updated] + list(plan.added)
        )
    else:
        by_ref = {s.ref: s for s in project.selections}
        for sel in plan.unchanged:
            by_ref[sel.ref] = sel
        for before, after in plan.updated:
            by_ref[before.ref] = after
        project.selections = list(by_ref.values()) + list(plan.added)
    save_project(project)
