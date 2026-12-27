from __future__ import annotations

import json
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app.config import PROJECTS_DIR
from app.models import Project, Scene


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def project_dir(project_id: str) -> Path:
    safe_id = "".join(c for c in project_id if c.isalnum() or c in ("-", "_"))
    if not safe_id:
        raise ValueError("Invalid project id")
    path = PROJECTS_DIR / safe_id
    path.mkdir(parents=True, exist_ok=True)
    (path / "assets").mkdir(exist_ok=True)
    (path / "renders").mkdir(exist_ok=True)
    return path


def save_project(project: Project) -> Project:
    pdir = project_dir(project.id)
    if not project.created_at:
        project.created_at = _now_iso()
    project.updated_at = _now_iso()
    meta_path = pdir / "project.json"
    meta_path.write_text(project.model_dump_json(indent=2), encoding="utf-8")
    return project


def load_project(project_id: str) -> Project | None:
    meta_path = PROJECTS_DIR / project_id / "project.json"
    if not meta_path.is_file():
        return None
    data = json.loads(meta_path.read_text(encoding="utf-8"))
    return Project.model_validate(data)


def list_projects() -> list[Project]:
    items: list[Project] = []
    if not PROJECTS_DIR.exists():
        return items
    for pdir in PROJECTS_DIR.iterdir():
        meta_path = pdir / "project.json"
        if pdir.is_dir() and meta_path.is_file():
            try:
                items.append(Project.model_validate(json.loads(meta_path.read_text(encoding="utf-8"))))
            except Exception:
                continue
    items.sort(key=lambda p: p.updated_at or p.created_at, reverse=True)
    return items


def delete_project(project_id: str) -> bool:
    pdir = PROJECTS_DIR / project_id
    if not pdir.is_dir():
        return False
    shutil.rmtree(pdir)
    return True


def create_default_project(title: str, topic: str = "", tone: str = "cinematic", voice: str = "en-AU-WilliamMultilingualNeural") -> Project:
    pid = f"doc-{uuid.uuid4().hex[:8]}"
    sample_scenes = [
        Scene(
            id=f"scene-{uuid.uuid4().hex[:6]}",
            title="Opening Hook",
            narration=(
                f"Every great story begins in the quiet moments before dawn. Today we explore {topic or 'the hidden wonders of our world'}."
            ),
            image_prompt=(
                f"cinematic documentary wide shot, {topic or 'misty mountain ridge at golden sunrise'}, dramatic natural lighting, 35mm film photography, ultra detailed"
            ),
            motion="zoom_in",
            duration_sec=6.0,
            lower_third="CHAPTER I • THE DAWN",
        ),
        Scene(
            id=f"scene-{uuid.uuid4().hex[:6]}",
            title="The Discovery",
            narration=(
                "Beneath the surface lies an intricate balance shaped over millions of years, waiting to be seen through a closer lens."
            ),
            image_prompt=(
                f"cinematic macro nature documentary shot, {topic or 'ancient forest canopy with sunbeams piercing morning fog'}, atmospheric depth, National Geographic style"
            ),
            motion="pan_left_right",
            duration_sec=6.0,
            lower_third="CHAPTER II • CLOSER LENS",
        ),
    ]
    proj = Project(
        id=pid,
        title=title,
        topic=topic,
        tone=tone,
        voice=voice,
        scenes=sample_scenes,
    )
    return save_project(proj)
