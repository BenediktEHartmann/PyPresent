"""Local, JSON-driven 3D award presentation and editor."""

from __future__ import annotations

import json
import math
import threading
import uuid
from pathlib import Path, PurePosixPath
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.datastructures import UploadFile

BASE_DIR = Path(__file__).resolve().parent
AWARDS_FILE = BASE_DIR / "awards.json"
IMAGES_DIR = BASE_DIR / "static" / "images"
TEMPLATES_DIR = BASE_DIR / "templates"
_awards_lock = threading.Lock()
_ALLOWED_IMAGE_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
}
_MAX_IMAGE_SIZE = 10 * 1024 * 1024

app = FastAPI(title="Freundeskreis Awards", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=TEMPLATES_DIR)


def load_awards() -> dict[str, Any]:
    """Read and validate the editable presentation document."""
    try:
        data = json.loads(AWARDS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Die Konfiguration {AWARDS_FILE.name} kann nicht gelesen werden.") from exc
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
        raise RuntimeError("awards.json muss ein Objekt mit einer steps-Liste enthalten.")
    for step in data["steps"]:
        if not isinstance(step, dict) or step.get("type") not in {"intro", "category", "winner", "outro"}:
            raise RuntimeError("Jeder Eintrag in awards.json braucht einen gültigen Step-Typ.")
        step.setdefault("id", uuid.uuid4().hex)
    return data


def save_awards(data: dict[str, Any]) -> None:
    """Persist edits with an atomic replacement so partial JSON is never served."""
    temporary_file = AWARDS_FILE.with_name(f".{AWARDS_FILE.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary_file.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary_file.replace(AWARDS_FILE)
    finally:
        temporary_file.unlink(missing_ok=True)


def _coordinates_for(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Lay out category/winner pairs while allowing per-step coordinate overrides."""
    category_positions: dict[str, tuple[float, float, float]] = {}
    category_number = 0
    winner_numbers: dict[str, int] = {}
    result: list[dict[str, Any]] = []

    for index, step in enumerate(steps):
        kind = step["type"]
        category_id = str(step.get("category_id", ""))
        if kind == "intro":
            values = {"x": 0, "y": 0, "z": 0, "scale": 1, "rotate": 0}
        elif kind == "category":
            values = {"x": (category_number + 1) * 2000, "y": 0, "z": 0, "scale": 1, "rotate": 0}
            category_positions[str(step.get("id", ""))] = (values["x"], values["y"], values["z"])
            category_number += 1
        elif kind == "winner":
            base_x, base_y, base_z = category_positions.get(category_id, ((category_number + 1) * 2000, 0, 0))
            winner_number = winner_numbers.get(category_id, 0)
            winner_numbers[category_id] = winner_number + 1
            values = {
                "x": base_x + 650 + winner_number * 180,
                "y": base_y + 420,
                "z": base_z - 350,
                "scale": 0.2,
                "rotate": 8,
            }
        elif kind == "outro":
            values = {"x": (category_number + 1) * 2000, "y": 900, "z": 0, "scale": 1, "rotate": 0}
        else:
            values = {"x": (index + 1) * 2000, "y": 0, "z": 0, "scale": 1, "rotate": 0}

        overrides = step.get("coordinates", {})
        if isinstance(overrides, dict):
            for name in values:
                override = overrides.get(name, overrides.get(f"data-{name}", overrides.get(f"data_{name}")))
                if isinstance(override, (int, float)) and math.isfinite(override):
                    values[name] = override
        result.append({**step, "coordinates": values})
    return result


def _asset_path(value: str) -> str:
    """Accept only paths inside the intended static asset directories."""
    path = PurePosixPath(value.strip())
    if ".." in path.parts:
        return ""
    if path.is_absolute() and path.parts[:3] == ("/", "static", "images"):
        return path.as_posix()
    if len(path.parts) >= 3 and path.parts[0:2] == ("static", "images") and ".." not in path.parts:
        return "/" + path.as_posix()
    return ""


def _audio_path(value: str) -> str:
    path = PurePosixPath(value.strip())
    if ".." in path.parts:
        return ""
    if path.is_absolute() and path.parts[:3] == ("/", "static", "audio"):
        return path.as_posix()
    if len(path.parts) >= 3 and path.parts[0:2] == ("static", "audio") and ".." not in path.parts:
        return "/" + path.as_posix()
    return ""


def _parse_nominees(value: str) -> list[dict[str, str]]:
    nominees = []
    for line in value.splitlines():
        name, separator, image = line.partition("|")
        name = name.strip()
        if name:
            nominee = {"name": name}
            if separator and _asset_path(image):
                nominee["image"] = _asset_path(image)
            nominees.append(nominee)
    return nominees


async def _save_image(upload: Any) -> str:
    if not isinstance(upload, UploadFile) or not upload.filename:
        return ""
    try:
        suffix = Path(upload.filename).suffix.lower()
        if suffix not in _ALLOWED_IMAGE_TYPES or upload.content_type != _ALLOWED_IMAGE_TYPES[suffix]:
            raise HTTPException(status_code=400, detail="Erlaubt sind JPG-, PNG-, GIF- und WebP-Bilder.")
        content = await upload.read(_MAX_IMAGE_SIZE + 1)
        if len(content) > _MAX_IMAGE_SIZE:
            raise HTTPException(status_code=413, detail="Das Bild darf höchstens 10 MB groß sein.")
        IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        filename = f"{uuid.uuid4().hex}{suffix}"
        (IMAGES_DIR / filename).write_bytes(content)
        return f"/static/images/{filename}"
    finally:
        await upload.close()


def _step_index(steps: list[dict[str, Any]], step_id: str) -> int:
    for index, step in enumerate(steps):
        if step.get("id") == step_id:
            return index
    raise HTTPException(status_code=404, detail="Step nicht gefunden.")


@app.get("/")
async def presentation(request: Request):
    data = load_awards()
    steps = _coordinates_for(data["steps"])
    categories = [step for step in data["steps"] if step["type"] == "category"]
    winners = [step for step in data["steps"] if step["type"] == "winner"]
    return templates.TemplateResponse(
        request=request,
        name="presentation.html",
        context={"title": data.get("title", "Freundeskreis Awards"), "steps": steps, "categories": categories, "winner_count": len(winners)},
    )


@app.get("/edit")
async def editor(request: Request, saved: bool = False):
    data = load_awards()
    categories = [step for step in data["steps"] if step["type"] == "category"]
    return templates.TemplateResponse(
        request=request,
        name="editor.html",
        context={"title": data.get("title", "Freundeskreis Awards"), "steps": data["steps"], "categories": categories, "saved": saved},
    )


@app.post("/edit/steps")
async def add_step(request: Request):
    form = await request.form()
    kind = str(form.get("type", ""))
    data = load_awards()
    steps = data["steps"]
    step_id = uuid.uuid4().hex

    if kind == "category":
        step = {
            "id": step_id,
            "type": "category",
            "title": str(form.get("title", "")).strip() or "Neue Kategorie",
            "description": str(form.get("description", "")).strip(),
            "nominees": _parse_nominees(str(form.get("nominees", ""))),
        }
        image = await _save_image(form.get("image"))
        if image:
            step["image"] = image
        outro_index = next((i for i, existing in enumerate(steps) if existing["type"] == "outro"), len(steps))
        steps.insert(outro_index, step)
    elif kind == "winner":
        category_id = str(form.get("category_id", ""))
        if not any(existing.get("id") == category_id and existing["type"] == "category" for existing in steps):
            raise HTTPException(status_code=400, detail="Bitte wähle eine vorhandene Kategorie.")
        step = {
            "id": step_id,
            "type": "winner",
            "category_id": category_id,
            "name": str(form.get("name", "")).strip() or "Noch geheim",
            "citation": str(form.get("citation", "")).strip(),
        }
        image = await _save_image(form.get("image"))
        if image:
            step["image"] = image
        sound = _audio_path(str(form.get("sound", "")))
        if sound:
            step["sound"] = sound
        category_index = _step_index(steps, category_id)
        insert_index = category_index + 1
        while insert_index < len(steps) and steps[insert_index].get("category_id") == category_id:
            insert_index += 1
        steps.insert(insert_index, step)
    else:
        raise HTTPException(status_code=400, detail="Der Step-Typ muss category oder winner sein.")

    with _awards_lock:
        save_awards(data)
    return RedirectResponse("/edit?saved=true", status_code=303)


@app.post("/edit/steps/{step_id}/update")
async def update_step(step_id: str, request: Request):
    form = await request.form()
    data = load_awards()
    step = data["steps"][_step_index(data["steps"], step_id)]
    if step["type"] == "category":
        step["title"] = str(form.get("title", "")).strip() or "Neue Kategorie"
        step["description"] = str(form.get("description", "")).strip()
        step["nominees"] = _parse_nominees(str(form.get("nominees", "")))
    elif step["type"] == "winner":
        step["name"] = str(form.get("name", "")).strip() or "Noch geheim"
        step["citation"] = str(form.get("citation", "")).strip()
        sound = _audio_path(str(form.get("sound", "")))
        if sound:
            step["sound"] = sound
        else:
            step.pop("sound", None)
    image = await _save_image(form.get("image"))
    if image:
        step["image"] = image
    elif form.get("current_image"):
        step["image"] = _asset_path(str(form.get("current_image")))
    else:
        step.pop("image", None)
    with _awards_lock:
        save_awards(data)
    return RedirectResponse("/edit?saved=true", status_code=303)


@app.post("/edit/steps/{step_id}/move")
async def move_step(step_id: str, request: Request):
    form = await request.form()
    data = load_awards()
    steps = data["steps"]
    index = _step_index(steps, step_id)
    direction = str(form.get("direction", ""))
    destination = index + (-1 if direction == "up" else 1 if direction == "down" else 0)
    if 0 <= destination < len(steps):
        steps[index], steps[destination] = steps[destination], steps[index]
        with _awards_lock:
            save_awards(data)
    return RedirectResponse("/edit?saved=true", status_code=303)


@app.post("/edit/steps/{step_id}/delete")
async def delete_step(step_id: str):
    data = load_awards()
    steps = data["steps"]
    index = _step_index(steps, step_id)
    removed = steps.pop(index)
    if removed["type"] == "category":
        steps[:] = [step for step in steps if step.get("category_id") != step_id]
    with _awards_lock:
        save_awards(data)
    return RedirectResponse("/edit?saved=true", status_code=303)