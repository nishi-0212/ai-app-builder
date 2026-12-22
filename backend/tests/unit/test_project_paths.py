"""Projects keep working after the app's folder is renamed (real files and database)."""

from __future__ import annotations

from app.database.connection import Database
from app.models.project import Project
from app.models.user import User
from app.services.project_paths import repair_moved_projects


def test_projects_are_found_again_after_the_folder_is_renamed(tmp_path, settings, db: Database):
    new_home = settings.workspaces_dir / "generated_projects" / "u1" / "1-todo"
    new_home.mkdir(parents=True)
    (settings.workspaces_dir / "github_projects" / "u1" / "4-cors").mkdir(parents=True)
    old_win = r"E:\Nishi\AIForBusiness\New folder (2)\workspaces\generated_projects\u1\1-todo"
    old_posix = "/srv/old-place/workspaces/github_projects/u1/4-cors"
    gone = r"E:\Nishi\AIForBusiness\New folder (2)\workspaces\generated_projects\u1\9-deleted"
    outside = str(tmp_path / "somewhere-else")
    with db.session() as s:
        s.add(User(id=1, email="a@b.co", password_hash="x"))
        s.flush()
        for i, path in enumerate([old_win, old_posix, gone, outside], 1):
            s.add(Project(user_id=1, name=f"p{i}", project_type="generated", status="ready", path=path))
    assert repair_moved_projects(db, settings) == 2
    with db.session() as s:
        paths = [p.path for p in s.query(Project).order_by(Project.name)]
    assert paths[0] == str(new_home.resolve())
    assert paths[1] == str((settings.workspaces_dir / "github_projects" / "u1" / "4-cors").resolve())
    assert paths[2] == gone and paths[3] == outside  # left alone: not found / not ours
    assert repair_moved_projects(db, settings) == 0  # nothing more to do
