from hdsemg_pipe.actions.enum.FolderNames import FolderNames
from hdsemg_pipe.controller.automatic_state_reconstruction import _relocate_misplaced_muedit_files

MUEDIT = FolderNames.DECOMPOSITION_MUEDIT.value
DUPS = FolderNames.DECOMPOSITION_REMOVED_DUPLICATES.value


def test_moves_old_layout_files_without_overwriting(tmp_path):
    src = tmp_path / DUPS
    src.mkdir()
    (src / "a.json").write_text("{}")
    (src / "a_muedit.mat").write_text("x")
    (src / "a_muedit.mat_edited.mat").write_text("x")
    (src / "b_muedit.mat").write_text("old")
    (tmp_path / MUEDIT).mkdir()
    (tmp_path / MUEDIT / "b_muedit.mat").write_text("new")

    moved = _relocate_misplaced_muedit_files(str(tmp_path))

    assert moved == ["a_muedit.mat", "a_muedit.mat_edited.mat"]
    assert (tmp_path / MUEDIT / "a_muedit.mat_edited.mat").exists()
    assert (src / "a.json").exists()  # inputs stay
    assert (src / "b_muedit.mat").read_text() == "old"  # conflict left in place
    assert (tmp_path / MUEDIT / "b_muedit.mat").read_text() == "new"


def test_noop_on_current_layout(tmp_path):
    assert _relocate_misplaced_muedit_files(str(tmp_path)) == []
