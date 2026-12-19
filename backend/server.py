
import os
import re
import io
import uuid
import zipfile
import mimetypes
import secrets

from pathlib import Path, PurePosixPath
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row

from vercel import blob

from fastapi import (
    FastAPI, UploadFile, File, Form,
    Request, HTTPException, Depends
)
from fastapi.responses import (
    Response, RedirectResponse, JSONResponse
)
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware


# =====================================================
# CONFIG
# =====================================================

BACKEND_DIR = Path(__file__).resolve().parent
ADMIN_DIR = BACKEND_DIR.parent

ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
SESSION_SECRET = os.getenv("SESSION_SECRET", "")

DATABASE_URL = os.getenv("DATABASE_URL", "")

MAX_UPLOAD_SIZE = 4 * 1024 * 1024
MAX_EXTRACTED_SIZE = 200 * 1024 * 1024
MAX_FILES = 5000

ALLOWED_EXTENSIONS = {
    ".html", ".htm", ".css", ".js", ".json",
    ".png", ".jpg", ".jpeg", ".webp", ".gif",
    ".svg", ".ico", ".mp3", ".wav", ".ogg",
    ".mp4", ".webm", ".glb", ".gltf", ".bin",
    ".txt", ".woff", ".woff2", ".ttf", ".otf",
    ".wasm"
}

BLOCKED_NAMES = {
    ".env", ".git", "__pycache__", "node_modules"
}

if os.getenv("VERCEL") and not SESSION_SECRET:
    raise RuntimeError("SESSION_SECRET is missing")

if not (ADMIN_DIR / "index.html").is_file():
    raise RuntimeError("Admin index.html not found")


app = FastAPI(
    title="VEXORYN STUDIOS Admin API",
    version="3.0.0"
)

app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET or "local-development-only-secret",
    same_site="lax",
    https_only=bool(os.getenv("VERCEL"))
)


# =====================================================
# DATABASE
# =====================================================

_schema_ready = False


@contextmanager
def database():
    if not DATABASE_URL:
        raise HTTPException(
            503,
            "DATABASE_URL is not configured"
        )

    with psycopg.connect(
        DATABASE_URL,
        row_factory=dict_row
    ) as connection:
        yield connection


def init_database():
    global _schema_ready

    if _schema_ready:
        return

    with database() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                entry_file TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'stopped',
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS project_files (
                id BIGSERIAL PRIMARY KEY,
                project_id TEXT NOT NULL
                    REFERENCES projects(id) ON DELETE CASCADE,
                file_path TEXT NOT NULL,
                blob_url TEXT NOT NULL,
                content_type TEXT NOT NULL,
                UNIQUE(project_id, file_path)
            )
        """)

    _schema_ready = True


def get_project(project_id):
    init_database()

    with database() as db:
        project = db.execute(
            "SELECT * FROM projects WHERE id = %s",
            (project_id,)
        ).fetchone()

    if not project:
        raise HTTPException(404, "Project not found")

    return project


# =====================================================
# AUTH
# =====================================================

def require_admin(request: Request):
    if not request.session.get("admin"):
        raise HTTPException(401, "Authentication required")
    return True


@app.post("/api/login")
async def login(request: Request):
    if not ADMIN_PASSWORD:
        raise HTTPException(
            503,
            "ADMIN_PASSWORD is not configured"
        )

    try:
        content_type = request.headers.get(
            "content-type", ""
        )

        if "application/json" in content_type:
            data = await request.json()
        else:
            data = await request.form()

        password = str(data.get("password", ""))

    except Exception:
        raise HTTPException(400, "Invalid login request")

    if not secrets.compare_digest(
        password, ADMIN_PASSWORD
    ):
        raise HTTPException(401, "Incorrect password")

    request.session.clear()
    request.session["admin"] = True

    return {"success": True}


@app.post("/api/logout")
async def logout(request: Request):
    request.session.clear()
    return {"success": True}


@app.get("/api/me")
async def me(request: Request):
    return {
        "authenticated": bool(
            request.session.get("admin")
        )
    }


# =====================================================
# FILE HELPERS
# =====================================================

def validate_path(filename):
    if not filename:
        raise HTTPException(400, "Empty filename")

    normalized = filename.replace("\\", "/")
    path = PurePosixPath(normalized)

    if path.is_absolute():
        raise HTTPException(400, "Absolute paths forbidden")

    if any(part in ("", "..") for part in path.parts):
        raise HTTPException(400, "Invalid path")

    if any(
        part.lower() in BLOCKED_NAMES
        for part in path.parts
    ):
        raise HTTPException(400, "Blocked filename")

    if ":" in normalized:
        raise HTTPException(400, "Invalid path")

    extension = Path(path.name).suffix.lower()

    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            400,
            f"Extension not allowed: {extension}"
        )

    return str(path)


def find_entry(files):
    preferred = [
        "index.html",
        "index.htm",
        "game.html",
        "main.html"
    ]

    for candidate in preferred:
        if candidate in files:
            return candidate

    html_files = sorted(
        path for path in files
        if path.lower().endswith(
            (".html", ".htm")
        )
    )

    if html_files:
        return html_files[0]

    raise HTTPException(
        400,
        "Project needs an HTML entry file"
    )


def content_type(filename):
    return mimetypes.guess_type(filename)[0] or (
        "application/octet-stream"
    )


# =====================================================
# BLOB STORAGE
# =====================================================

async def save_blob(project_id, filename, data):
    pathname = f"projects/{project_id}/{filename}"

    result = await blob.put_blob(
        pathname,
        data,
        access="public",
        content_type=content_type(filename),
        allow_overwrite=True
    )

    return result.url


async def get_blob_data(url):
    result = await blob.get_blob(
        url,
        access="public"
    )
    return result.body


async def delete_blob_files(urls):
    if urls:
        await blob.delete_blob(urls)


# =====================================================
# ZIP EXTRACTION
# =====================================================

def extract_zip(data):
    extracted = {}
    total_size = 0

    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise HTTPException(400, "Invalid ZIP file")

    with archive:
        entries = archive.infolist()

        if len(entries) > MAX_FILES:
            raise HTTPException(400, "Too many ZIP files")

        for entry in entries:
            if entry.is_dir():
                continue

            filename = validate_path(entry.filename)

            unix_mode = (
                entry.external_attr >> 16
            ) & 0o170000

            if unix_mode == 0o120000:
                raise HTTPException(
                    400,
                    "Symbolic links are forbidden"
                )

            total_size += entry.file_size

            if total_size > MAX_EXTRACTED_SIZE:
                raise HTTPException(
                    413,
                    "Extracted project is too large"
                )

            extracted[filename] = archive.read(entry)

    return extracted


# =====================================================
# PROJECT LIST
# =====================================================

def project_response(project):
    return {
        "id": project["id"],
        "name": project["name"],
        "entry_file": project["entry_file"],
        "status": project["status"],
        "running": project["status"] == "running",
        "created_at": project["created_at"],
        "play_url": f"/play/{project['id']}/"
    }


@app.get("/api/projects")
async def list_projects(
    _: bool = Depends(require_admin)
):
    init_database()

    with database() as db:
        projects = db.execute("""
            SELECT *
            FROM projects
            ORDER BY created_at DESC
        """).fetchall()

    return {
        "success": True,
        "projects": [
            project_response(project)
            for project in projects
        ]
    }


# =====================================================
# UPLOAD
# =====================================================

@app.post("/api/projects")
@app.post("/api/projects/upload")
async def upload_project(
    name: str = Form(""),
    files: list[UploadFile] = File(...),
    _: bool = Depends(require_admin)
):
    init_database()

    if not files:
        raise HTTPException(400, "No files uploaded")

    if len(files) > MAX_FILES:
        raise HTTPException(400, "Too many files")

    total_upload = 0
    extracted_files = {}

    try:
        for uploaded in files:
            filename = uploaded.filename or ""
            data = await uploaded.read(
                MAX_UPLOAD_SIZE + 1
            )

            total_upload += len(data)

            if total_upload > MAX_UPLOAD_SIZE:
                raise HTTPException(
                    413,
                    "Upload exceeds 4 MB limit. "
                    "Direct Blob uploads are required for larger files."
                )

            if filename.lower().endswith(".zip"):
                zip_contents = extract_zip(data)
                extracted_files.update(zip_contents)
            else:
                safe_path = validate_path(filename)
                extracted_files[safe_path] = data

        if not extracted_files:
            raise HTTPException(400, "Project is empty")

        if len(extracted_files) > MAX_FILES:
            raise HTTPException(400, "Too many extracted files")

        entry_file = find_entry(extracted_files)
        project_id = uuid.uuid4().hex

        project_name = (
            Path(name).name.strip() or "Untitled Game"
        )[:100]

        uploaded_urls = []

        try:
            for filename, data in extracted_files.items():
                url = await save_blob(
                    project_id,
                    filename,
                    data
                )

                uploaded_urls.append(
                    (filename, url, content_type(filename))
                )

            with database() as db:
                db.execute("""
                    INSERT INTO projects (
                        id, name, entry_file, status
                    )
                    VALUES (%s, %s, %s, %s)
                """, (
                    project_id,
                    project_name,
                    entry_file,
                    "stopped"
                ))

                for filename, url, mime in uploaded_urls:
                    db.execute("""
                        INSERT INTO project_files (
                            project_id,
                            file_path,
                            blob_url,
                            content_type
                        )
                        VALUES (%s, %s, %s, %s)
                    """, (
                        project_id,
                        filename,
                        url,
                        mime
                    ))

        except Exception:
            await delete_blob_files([
                item[1] for item in uploaded_urls
            ])
            raise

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
                "play_url": f"/play/{project_id}/"
            }
        }

    finally:
        for uploaded in files:
            await uploaded.close()


# =====================================================
# START
# =====================================================

@app.post("/api/projects/{project_id}/start")
async def start_project(
    project_id: str,
    _: bool = Depends(require_admin)
):
    project = get_project(project_id)

    with database() as db:
        file = db.execute("""
            SELECT id
            FROM project_files
            WHERE project_id = %s
            AND file_path = %s
        """, (
            project_id,
            project["entry_file"]
        )).fetchone()

        if not file:
            raise HTTPException(404, "Entry file not found")

        db.execute("""
            UPDATE projects
            SET status = 'running'
            WHERE id = %s
        """, (project_id,))

    return {
        "success": True,
        "message": "Project is ready to play",
        "play_url": f"/play/{project_id}/"
    }


# =====================================================
# STOP
# =====================================================

@app.post("/api/projects/{project_id}/stop")
async def stop_project(
    project_id: str,
    _: bool = Depends(require_admin)
):
    get_project(project_id)

    with database() as db:
        db.execute("""
            UPDATE projects
            SET status = 'stopped'
            WHERE id = %s
        """, (project_id,))

    return {
        "success": True,
        "message": "Project stopped"
    }


# =====================================================
# DELETE
# =====================================================

@app.delete("/api/projects/{project_id}")
async def delete_project(
    project_id: str,
    _: bool = Depends(require_admin)
):
    get_project(project_id)

    with database() as db:
        rows = db.execute("""
            SELECT blob_url
            FROM project_files
            WHERE project_id = %s
        """, (project_id,)).fetchall()

    urls = [row["blob_url"] for row in rows]

    await delete_blob_files(urls)

    with database() as db:
        db.execute("""
            DELETE FROM projects
            WHERE id = %s
        """, (project_id,))

    return {
        "success": True,
        "message": "Project deleted"
    }


# =====================================================
# PLAY
# =====================================================

async def find_project_file(project_id, filename):
    get_project(project_id)

    with database() as db:
        result = db.execute("""
            SELECT blob_url, content_type
            FROM project_files
            WHERE project_id = %s
            AND file_path = %s
        """, (
            project_id,
            filename
        )).fetchone()

    if not result:
        raise HTTPException(404, "File not found")

    return result


@app.get("/play/{project_id}/")
async def play_project(project_id: str):
    project = get_project(project_id)

    result = await find_project_file(
        project_id,
        project["entry_file"]
    )

    data = await get_blob_data(result["blob_url"])

    return Response(
        content=data,
        media_type="text/html"
    )


@app.get("/play/{project_id}/{file_path:path}")
async def play_project_file(
    project_id: str,
    file_path: str
):
    filename = validate_path(file_path)

    result = await find_project_file(
        project_id,
        filename
    )

    data = await get_blob_data(result["blob_url"])

    return Response(
        content=data,
        media_type=result["content_type"]
    )


# =====================================================
# HEALTH
# =====================================================

@app.get("/api/health")
async def health():
    return {
        "status": "online",
        "service": "VEXORYN STUDIOS Admin API",
        "version": "3.0.0"
    }


# =====================================================
# FRONTEND
# =====================================================

@app.get("/")
async def root():
    return RedirectResponse("/admin/")


@app.get("/admin")
async def admin_redirect():
    return RedirectResponse("/admin/")


app.mount(
    "/admin",
    StaticFiles(
        directory=str(ADMIN_DIR),
        html=True
    ),
    name="admin"
)
