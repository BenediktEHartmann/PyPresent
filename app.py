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
AUDIO_DIR = BASE_DIR / "static" / "audio"
TEMPLATES_DIR = BASE_DIR / "templates"
_awards_lock = threading.Lock()
_ALLOWED_IMAGE_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
}
_ALLOWED_AUDIO_TYPES = {
    ".aac": {"audio/aac", "audio/x-aac"},
    ".m4a": {"audio/mp4", "audio/x-m4a"},
    ".mp3": {"audio/mpeg", "audio/mp3"},
    ".ogg": {"audio/ogg", "application/ogg"},
    ".wav": {"audio/wav", "audio/x-wav", "audio/wave"},
    ".webm": {"audio/webm"},
}
_MAX_IMAGE_SIZE = 10 * 1024 * 1024
_MAX_AUDIO_SIZE = 20 * 1024 * 1024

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
    _normalize_people(data)
    return data


def _normalize_people(data: dict[str, Any]) -> None:
    """Normalize legacy nominee entries into reusable people and category assignments."""
    people = data.setdefault("people", [])
    if not isinstance(people, list):
        people = data["people"] = []
    people_by_id: dict[str, dict[str, Any]] = {}
    people_by_name: dict[str, dict[str, Any]] = {}
    for person in people:
        if not isinstance(person, dict) or not str(person.get("name", "")).strip():
            continue
        person["name"] = str(person["name"]).strip()
        person.setdefault("id", uuid.uuid5(uuid.NAMESPACE_URL, f"pypresent-person:{person['name']}").hex)
        people_by_id[str(person["id"])] = person
        people_by_name.setdefault(person["name"].casefold(), person)

    for step in data["steps"]:
        if step["type"] != "category":
            continue
        assignments: list[dict[str, str]] = []
        existing_assignments = step.get("people", [])
        if isinstance(existing_assignments, list):
            for assignment in existing_assignments:
                if not isinstance(assignment, dict):
                    continue
                person = people_by_id.get(str(assignment.get("person_id", "")))
                if person:
                    assignments.append({"person_id": str(person["id"]), "title": str(assignment.get("title", ""))})

        legacy_nominees = step.get("nominees", [])
        if isinstance(legacy_nominees, list):
            assigned_ids = {assignment["person_id"] for assignment in assignments}
            for nominee in legacy_nominees:
                name = str(nominee.get("name", "") if isinstance(nominee, dict) else nominee).strip()
                if not name:
                    continue
                person = people_by_name.get(name.casefold())
                if not person:
                    person = {
                        "id": uuid.uuid5(uuid.NAMESPACE_URL, f"pypresent-person:{name}").hex,
                        "name": name,
                    }
                    if isinstance(nominee, dict) and _asset_path(str(nominee.get("image", ""))):
                        person["image"] = _asset_path(str(nominee["image"]))
                    people.append(person)
                    people_by_id[str(person["id"])] = person
                    people_by_name[name.casefold()] = person
                person_id = str(person["id"])
                if person_id not in assigned_ids:
                    assignments.append({"person_id": person_id, "title": str(nominee.get("title", "") if isinstance(nominee, dict) else "")})
                    assigned_ids.add(person_id)
        step["people"] = assignments
        step.pop("nominees", None)


def _category_people(step: dict[str, Any], people: list[dict[str, Any]]) -> list[dict[str, Any]]:
    people_by_id = {str(person.get("id", "")): person for person in people}
    result = []
    for assignment in step.get("people", []):
        person = people_by_id.get(str(assignment.get("person_id", "")))
        if person:
            result.append({**person, "person_id": str(person["id"]), "title": assignment.get("title", "")})
    return result


def _category_assignments(form: Any, people: list[dict[str, Any]]) -> list[dict[str, str]]:
    people_by_id = {str(person.get("id", "")) for person in people}
    person_ids = form.getlist("person_id")
    titles = form.getlist("person_title")
    assignments = []
    assigned_ids = set()
    for index, person_id in enumerate(person_ids):
        person_id = str(person_id)
        if person_id not in people_by_id or person_id in assigned_ids:
            continue
        assignments.append({"person_id": person_id, "title": str(titles[index] if index < len(titles) else "").strip()})
        assigned_ids.add(person_id)
    return assignments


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


async def _save_audio(upload: Any) -> str:
    if not isinstance(upload, UploadFile) or not upload.filename:
        return ""
    try:
        suffix = Path(upload.filename).suffix.lower()
        if suffix not in _ALLOWED_AUDIO_TYPES or upload.content_type not in _ALLOWED_AUDIO_TYPES[suffix]:
            raise HTTPException(status_code=400, detail="Erlaubt sind MP3-, WAV-, OGG-, M4A-, AAC- und WebM-Audiodateien.")
        content = await upload.read(_MAX_AUDIO_SIZE + 1)
        if len(content) > _MAX_AUDIO_SIZE:
            raise HTTPException(status_code=413, detail="Die Audiodatei darf höchstens 20 MB groß sein.")
        AUDIO_DIR.mkdir(parents=True, exist_ok=True)
        filename = f"{uuid.uuid4().hex}{suffix}"
        (AUDIO_DIR / filename).write_bytes(content)
        return f"/static/audio/{filename}"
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
    display_steps = [
        {**step, "people": _category_people(step, data["people"])} if step["type"] == "category" else step
        for step in data["steps"]
    ]
    steps = _coordinates_for(display_steps)
    categories = [step for step in display_steps if step["type"] == "category"]
    winners = [step for step in data["steps"] if step["type"] == "winner"]
    return templates.TemplateResponse(
        request=request,
        name="presentation.html",
        context={"title": data.get("title", "Freundeskreis Awards"), "steps": steps, "categories": categories, "winner_count": len(winners)},
    )


@app.get("/edit")
async def editor(request: Request, saved: bool = False):
    data = load_awards()
    steps = [
        {**step, "people": _category_people(step, data["people"])} if step["type"] == "category" else step
        for step in data["steps"]
    ]
    categories = [step for step in steps if step["type"] == "category"]
    return templates.TemplateResponse(
        request=request,
        name="editor.html",
        context={"title": data.get("title", "Freundeskreis Awards"), "steps": steps, "categories": categories, "people": data["people"], "saved": saved},
    )


@app.post("/edit/people")
async def add_person(request: Request):
    form = await request.form()
    name = str(form.get("name", "")).strip()
    if not name:
        raise HTTPException(status_code=400, detail="Bitte gib einen Namen ein.")
    data = load_awards()
    if any(str(person.get("name", "")).casefold() == name.casefold() for person in data["people"]):
        raise HTTPException(status_code=400, detail="Diese Person ist bereits angelegt.")
    person = {"id": uuid.uuid4().hex, "name": name}
    image = await _save_image(form.get("image"))
    if image:
        person["image"] = image
    data["people"].append(person)
    with _awards_lock:
        save_awards(data)
    return RedirectResponse("/edit?saved=true", status_code=303)


@app.post("/edit/people/{person_id}/update")
async def update_person(person_id: str, request: Request):
    form = await request.form()
    data = load_awards()
    person = next((person for person in data["people"] if str(person.get("id")) == person_id), None)
    if not person:
        raise HTTPException(status_code=404, detail="Person nicht gefunden.")
    name = str(form.get("name", "")).strip()
    if not name:
        raise HTTPException(status_code=400, detail="Bitte gib einen Namen ein.")
    if any(existing is not person and str(existing.get("name", "")).casefold() == name.casefold() for existing in data["people"]):
        raise HTTPException(status_code=400, detail="Diese Person ist bereits angelegt.")
    person["name"] = name
    image = await _save_image(form.get("image"))
    if image:
        person["image"] = image
    elif form.get("current_image"):
        person["image"] = _asset_path(str(form.get("current_image")))
    else:
        person.pop("image", None)
    with _awards_lock:
        save_awards(data)
    return RedirectResponse("/edit?saved=true", status_code=303)


@app.post("/edit/people/{person_id}/delete")
async def delete_person(person_id: str):
    data = load_awards()
    people = data["people"]
    if not any(str(person.get("id")) == person_id for person in people):
        raise HTTPException(status_code=404, detail="Person nicht gefunden.")
    people[:] = [person for person in people if str(person.get("id")) != person_id]
    for step in data["steps"]:
        if step["type"] == "category":
            step["people"] = [assignment for assignment in step.get("people", []) if str(assignment.get("person_id")) != person_id]
        elif step["type"] == "winner" and str(step.get("person_id", "")) == person_id:
            step.pop("person_id", None)
    with _awards_lock:
        save_awards(data)
    return RedirectResponse("/edit?saved=true", status_code=303)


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
            "people": _category_assignments(form, data["people"]),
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
        sound = await _save_audio(form.get("sound"))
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
        step["people"] = _category_assignments(form, data["people"])
        step.pop("nominees", None)
    elif step["type"] == "winner":
        step["name"] = str(form.get("name", "")).strip() or "Noch geheim"
        step["citation"] = str(form.get("citation", "")).strip()
        sound = await _save_audio(form.get("sound"))
        if sound:
            step["sound"] = sound
        elif form.get("current_sound"):
            step["sound"] = _audio_path(str(form.get("current_sound")))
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