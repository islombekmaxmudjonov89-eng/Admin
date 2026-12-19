
import os
import re
import uuid
import shutil
import zipfile
import sqlite3
import secrets

from pathlib import Path, PurePosixPath
from contextlib import contextmanager

from fastapi import (
    FastAPI,
    UploadFile,
    File,
    Form,
    Request,
    HTTPException,
    Depends,
)
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware


# =========================================================
# PATHS
# =========================================================

BACKEND_DIR = Path(__file__).resolve().parent
ADMIN_DIR = BACKEND_DIR.parent

PROJECTS_DIR = BACKEND_DIR / "projects"
RUNNING_GAMES_DIR = BACKEND_DIR / "running_games"
DATABASE = BACKEND_DIR / "vexoryn.db"

PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
RUNNING_GAMES_DIR.mkdir(parents=True, exist_ok=True)

if not (ADMIN_DIR / "index.html").is_file():
    raise RuntimeError(f"Admin index.html not found: {ADMIN_DIR}")


# =========================================================
# CONFIGURATION
# =========================================================

ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
SESSION_SECRET = os.getenv("SESSION_SECRET") or secrets.token_hex(32)

MAX_UPLOAD_SIZE = 200 * 1024 * 1024
MAX_FILES = 5000

ALLOWED_EXTENSIONS = {
    ".html", ".htm", ".css", ".js", ".json",
    ".png", ".jpg", ".jpeg", ".webp", ".gif",
    ".svg", ".ico", ".mp3", ".wav", ".ogg",
    ".mp4", ".webm", ".glb", ".gltf", ".bin",
    ".txt", ".woff", ".woff2", ".ttf", ".otf",
    ".wasm",
}

BLOCKED_NAMES = {
    ".env",
    ".git",
    "__pycache__",
    "node_modules",
}

app = FastAPI(
    title="VEXORYN STUDIOS Admin API",
    version="2.0.0",
)

app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET,
    same_site="lax",
    https_only=os.getenv("SESSION_HTTPS_ONLY", "false").lower() == "true",
)


# =========================================================
# DATABASE
# =========================================================

@contextmanager
def database():
    connection = sqlite3.connect(DATABASE)
    connection.row_factory = sqlite3.Row

    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def init_database():
    with database() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                folder TEXT NOT NULL,
                entry_file TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'stopped',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)


init_database()


# =========================================================
# HELPERS
# =========================================================

def safe_name(value: str) -> str:
    value = Path(value).name
    value = re.sub(r"[^a-zA-Z0-9._ -]", "", value)
    value = value.strip(" .")
    return value or "Untitled"


def validate_relative_path(filename: str) -> Path:
    if not filename:
        raise HTTPException(400, "File name is empty")

    normalized = filename.replace("\\", "/")
    pure_path = PurePosixPath(normalized)

    if pure_path.is_absolute():
        raise HTTPException(400, "Absolute paths are not allowed")

    if any(part in ("..", "") for part in pure_path.parts):
        raise HTTPException(400, "Invalid file path")

    if any(part.lower() in BLOCKED_NAMES for part in pure_path.parts):
        raise HTTPException(400, "This file or folder is not allowed")

    if ":" in normalized:
        raise HTTPException(400, "Invalid file path")

    extension = Path(pure_path.name).suffix.lower()

    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            400,
            f"File extension is not allowed: {extension}"
        )

    return Path(*pure_path.parts)


def safe_project_path(project_id: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", project_id):
        raise HTTPException(404, "Project not found")

    path = (PROJECTS_DIR / project_id).resolve()

    if not path.is_relative_to(PROJECTS_DIR.resolve()):
        raise HTTPException(403, "Invalid project path")

    if not path.is_dir():
        raise HTTPException(404, "Project files not found")

    return path


def get_project(project_id: str):
    with database() as db:
        project = db.execute(
            "SELECT * FROM projects WHERE id = ?",
            (project_id,)
        ).fetchone()

    if project is None:
        raise HTTPException(404, "Project not found")

    return dict(project)


def require_admin(request: Request):
    if not request.session.get("admin"):
        raise HTTPException(401, "Authentication required")

    return True


def find_entry_file(project_folder: Path) -> str:
    candidates = [
        "index.html",
        "index.htm",
        "game.html",
        "main.html",
    ]

    for candidate in candidates:
        if (project_folder / candidate).is_file():
            return candidate

    html_files = sorted(project_folder.glob("*.html"))

    if html_files:
        return html_files[0].name

    html_files = sorted(project_folder.glob("*.htm"))

    if html_files:
        return html_files[0].name

    raise HTTPException(
        400,
        "Project must contain an index.html or another HTML file"
    )


def project_response(project):
    return {
        "id": project["id"],
        "name": project["name"],
        "entry_file": project["entry_file"],
        "status": project["status"],
        "running": project["status"] == "running",
        "created_at": project["created_at"],
        "play_url": f"/play/{project['id']}/",
    }


# =========================================================
# ZIP EXTRACTION
# =========================================================

def extract_zip_safely(zip_path: Path, destination: Path):
    total_size = 0

    with zipfile.ZipFile(zip_path, "r") as archive:
        entries = archive.infolist()

        if len(entries) > MAX_FILES:
            raise HTTPException(400, "ZIP contains too many files")

        for entry in entries:
            if entry.is_dir():
                continue

            relative_path = validate_relative_path(entry.filename)

            # ZIP symlink fayllarini qabul qilmaymiz.
            unix_mode = (entry.external_attr >> 16) & 0o170000
            if unix_mode == 0o120000:
                raise HTTPException(400, "Symbolic links are not allowed")

            total_size += entry.file_size

            if total_size > MAX_UPLOAD_SIZE:
                raise HTTPException(413, "ZIP is too large")

            target = (destination / relative_path).resolve()

            if not target.is_relative_to(destination.resolve()):
                raise HTTPException(400, "Invalid ZIP file path")

            target.parent.mkdir(parents=True, exist_ok=True)

            with archive.open(entry, "r") as source:
                with target.open("wb") as output:
                    shutil.copyfileobj(source, output)


# =========================================================
# ROOT AND ADMIN FRONTEND
# =========================================================

@app.get("/")
async def root():
    return RedirectResponse("/admin/")


@app.get("/admin")
async def admin_redirect():
    return RedirectResponse("/admin/")


# =========================================================
# AUTHENTICATION
# =========================================================

@app.post("/api/login")
async def login(request: Request):
    if not ADMIN_PASSWORD:
        raise HTTPException(
            503,
            "ADMIN_PASSWORD environment variable is not configured"
        )

    content_type = request.headers.get("content-type", "")

    try:
        if "application/json" in content_type:
            data = await request.json()
        else:
            data = await request.form()
    except Exception:
        raise HTTPException(400, "Invalid login request")

    password = str(data.get("password", ""))

    if not secrets.compare_digest(password, ADMIN_PASSWORD):
        raise HTTPException(401, "Incorrect password")

    request.session.clear()
    request.session["admin"] = True

    return {
        "success": True,
        "message": "Login successful",
    }


@app.post("/api/logout")
async def logout(request: Request):
    request.session.clear()

    return {
        "success": True,
        "message": "Logged out",
    }


@app.get("/api/me")
async def current_admin(request: Request):
    return {
        "authenticated": bool(request.session.get("admin"))
    }


# =========================================================
# PROJECT LIST
# =========================================================

@app.get("/api/projects")
async def list_projects(_: bool = Depends(require_admin)):
    with database() as db:
        projects = db.execute("""
            SELECT *
            FROM projects
            ORDER BY created_at DESC
        """).fetchall()

    return {
        "success": True,
        "projects": [
            project_response(dict(project))
            for project in projects
        ],
    }


# =========================================================
# UPLOAD PROJECT
# =========================================================

@app.post("/api/projects")
@app.post("/api/projects/upload")
async def upload_project(
    request: Request,
    name: str = Form(""),
    files: list[UploadFile] = File(...),
    _: bool = Depends(require_admin),
):
    if not files:
        raise HTTPException(400, "No files uploaded")

    if len(files) > MAX_FILES:
        raise HTTPException(400, "Too many uploaded files")

    project_id = uuid.uuid4().hex
    project_folder = PROJECTS_DIR / project_id

    project_folder.mkdir(parents=True, exist_ok=False)

    total_size = 0
    zip_files = []

    try:
        for uploaded_file in files:
            filename = uploaded_file.filename or ""

            if filename.lower().endswith(".zip"):
                zip_path = project_folder / f"upload_{uuid.uuid4().hex}.zip"

                with zip_path.open("wb") as output:
                    while True:
                        chunk = await uploaded_file.read(1024 * 1024)

                        if not chunk:
                            break

                        total_size += len(chunk)

                        if total_size > MAX_UPLOAD_SIZE:
                            raise HTTPException(413, "Upload is too large")

                        output.write(chunk)

                zip_files.append(zip_path)
                continue

            relative_path = validate_relative_path(filename)
            target = (project_folder / relative_path).resolve()

            if not target.is_relative_to(project_folder.resolve()):
                raise HTTPException(400, "Invalid file path")

            target.parent.mkdir(parents=True, exist_ok=True)

            with target.open("wb") as output:
                while True:
                    chunk = await uploaded_file.read(1024 * 1024)

                    if not chunk:
                        break

                    total_size += len(chunk)

                    if total_size > MAX_UPLOAD_SIZE:
                        raise HTTPException(413, "Upload is too large")

                    output.write(chunk)

        for zip_path in zip_files:
            extract_zip_safely(zip_path, project_folder)
            zip_path.unlink(missing_ok=True)

        entry_file = find_entry_file(project_folder)
        project_name = safe_name(name or "Untitled Game")

        with database() as db:
            db.execute("""
                INSERT INTO projects (
                    id, name, folder, entry_file, status
                )
                VALUES (?, ?, ?, ?, ?)
            """, (
                project_id,
                project_name,
                project_id,
                entry_file,
                "stopped",
            ))

        return {
            "success": True,
            "message": "Project uploaded successfully",
            "play_url": f"/play/{project_id}/",
            "project": {
                "id": project_id,
                "name": project_name,
                "entry_file": entry_file,
                "status": "stopped",
                "running": False,
                "play_url": f"/play/{project_id}/",
            },
        }

    except Exception:
        shutil.rmtree(project_folder, ignore_errors=True)
        raise

    finally:
        for uploaded_file in files:
            await uploaded_file.close()


# =========================================================
# START PROJECT
# =========================================================

@app.post("/api/projects/{project_id}/start")
async def start_project(
    project_id: str,
    _: bool = Depends(require_admin),
):
    project = get_project(project_id)
    project_folder = safe_project_path(project_id)

    if not (project_folder / project["entry_file"]).is_file():
        raise HTTPException(404, "Entry file not found")

    with database() as db:
        db.execute(
            "UPDATE projects SET status = ? WHERE id = ?",
            ("running", project_id)
        )

    return {
        "success": True,
        "message": "Project is ready to play",
        "play_url": f"/play/{project_id}/",
    }


# =========================================================
# STOP PROJECT
# =========================================================

@app.post("/api/projects/{project_id}/stop")
async def stop_project(
    project_id: str,
    _: bool = Depends(require_admin),
):
    get_project(project_id)

    with database() as db:
        db.execute(
            "UPDATE projects SET status = ? WHERE id = ?",
            ("stopped", project_id)
        )

    return {
        "success": True,
        "message": "Project stopped",
    }


# =========================================================
# DELETE PROJECT
# =========================================================

@app.delete("/api/projects/{project_id}")
async def delete_project(
    project_id: str,
    _: bool = Depends(require_admin),
):
    get_project(project_id)

    with database() as db:
        db.execute(
            "DELETE FROM projects WHERE id = ?",
            (project_id,)
        )

    shutil.rmtree(
        PROJECTS_DIR / project_id,
        ignore_errors=True,
    )

    return {
        "success": True,
        "message": "Project deleted",
    }


# =========================================================
# PLAY PROJECT
# =========================================================

@app.get("/play/{project_id}/")
async def play_project(project_id: str):
    project = get_project(project_id)
    project_folder = safe_project_path(project_id)

    entry_path = project_folder / project["entry_file"]

    if not entry_path.is_file():
        raise HTTPException(404, "Game entry file not found")

    return FileResponse(entry_path, media_type="text/html")


@app.get("/play/{project_id}/{file_path:path}")
async def play_project_file(
    project_id: str,
    file_path: str,
):
    project_folder = safe_project_path(project_id)

    relative_path = validate_relative_path(file_path)
    target = (project_folder / relative_path).resolve()

    if not target.is_relative_to(project_folder.resolve()):
        raise HTTPException(403, "Invalid file path")

    if not target.is_file():
        raise HTTPException(404, "File not found")

    return FileResponse(target)


# =========================================================
# HEALTH CHECK
# =========================================================

@app.get("/api/health")
async def health():
    return {
        "status": "online",
        "service": "VEXORYN STUDIOS Admin API",
        "version": "2.0.0",
    }


# =========================================================
# STATIC ADMIN FRONTEND
# =========================================================

app.mount(
    "/admin",
    StaticFiles(directory=str(ADMIN_DIR), html=True),
    name="admin",
)
