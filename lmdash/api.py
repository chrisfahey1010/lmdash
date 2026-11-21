"""One origin for the dashboard and its local control API."""

import shlex
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ModelInput(Input):
    model_id: str = Field(min_length=1, max_length=128)
    options: dict[str, Any]


class LaunchConfiguration(ModelInput):
    preset_id: str | None = Field(None, min_length=1, max_length=128)


class Launch(LaunchConfiguration):
    expected_run_id: str | None = Field(None, min_length=1, max_length=128)


class Confirmation(Input):
    expected_run_id: str = Field(min_length=1, max_length=128)


class PresetOptions(Input):
    options: dict[str, Any]


class SavePreset(PresetOptions):
    name: str = Field(min_length=1, max_length=80)


class Add(Input):
    path: str = Field(min_length=1, max_length=4096)


def create_app(*, backend, port: int, static_dir: Path | None = None) -> FastAPI:
    app = FastAPI(title="LMDash", docs_url=None, redoc_url=None, openapi_url=None)
    hosts = {f"{h}:{port}" for h in ("127.0.0.1", "localhost")}
    if port == 80:
        hosts.update(("127.0.0.1", "localhost"))

    @app.middleware("http")
    async def local_requests(request: Request, call_next):
        host = request.headers.get("host", "")
        origin = request.headers.get("origin")
        if host not in hosts or (origin and origin != f"http://{host}"):
            return JSONResponse({"detail": "Use the local LMDash origin."}, 403)
        if request.method not in ("GET", "HEAD"):
            if request.headers.get("x-lmdash-request") != "1":
                return JSONResponse({"detail": "Missing local request header."}, 403)
            if (
                request.headers.get("content-type", "").split(";")[0].strip()
                != "application/json"
            ):
                return JSONResponse(
                    {"detail": "Expected an application/json request."}, 415
                )
            length = request.headers.get("content-length", "")
            if not length.isdecimal() or len(length) > 6 or int(length) > 64 * 1024:
                return JSONResponse(
                    {"detail": "Request must have a bounded JSON body."}, 413
                )
        response = await call_next(request)
        response.headers.update(
            {
                "X-Frame-Options": "DENY",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'",
            }
        )
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/health")
    def health():
        return {"app": "lmdash", "status": "ok"}

    @app.exception_handler(RequestValidationError)
    async def validation_error(_, exc):
        errors = exc.errors()
        return JSONResponse(
            {
                "detail": "; ".join(
                    f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in errors[:4]
                )
            },
            422,
        )

    @app.exception_handler(ValueError)
    async def user_error(_, exc):
        return JSONResponse({"detail": str(exc)}, 422)

    @app.exception_handler(RuntimeError)
    async def conflict(_, exc):
        return JSONResponse({"detail": str(exc)}, 409)

    @app.exception_handler(OSError)
    async def machine_error(_, exc):
        return JSONResponse({"detail": f"Local operation failed: {exc}"}, 503)

    def model(model_id):
        for item in backend.library.models():
            if item["id"] == model_id:
                return item
        raise HTTPException(404, "Model is not in the library.")

    def command(model_id, options):
        argv = backend.build_argv(backend.binary, model(model_id), options)
        if int(options.get("port", 8080)) == port:
            raise ValueError("Inference port cannot be the dashboard port.")
        return argv

    def launch_args(data: ModelInput):
        argv = command(data.model_id, data.options)
        return argv, argv[argv.index("--alias") + 1], int(data.options.get("port", 8080))

    @app.get("/api/library")
    def library():
        return {
            "models": backend.library.models(),
            "root": str(backend.root),
            "engine": backend.capabilities(backend.binary),
        }

    @app.post("/api/library/scan")
    def scan():
        return {"result": backend.library.scan()}

    @app.post("/api/library/add")
    def add(data: Add):
        return {"model": backend.library.add(data.path)}

    @app.post("/api/library/{model_id}/refresh")
    def refresh_model(model_id: str):
        return {"model": backend.library.add(model(model_id)["path"])}

    @app.get("/api/presets/{model_id}")
    def presets(model_id: str):
        model(model_id)
        return {"presets": backend.library.presets(model_id)}

    @app.post("/api/presets/{model_id}")
    def save(model_id: str, data: SavePreset):
        command(model_id, data.options)
        if not data.name.strip():
            raise ValueError("Give the preset a name.")
        return {
            "preset": backend.library.save_preset(
                model_id, data.name.strip(), data.options, create_only=True
            )
        }

    @app.post("/api/presets/{model_id}/{preset_id}")
    def update_preset(model_id: str, preset_id: str, data: PresetOptions):
        command(model_id, data.options)
        preset = backend.library.update_preset(model_id, preset_id, data.options)
        if preset is None:
            raise HTTPException(404, "The selected preset is no longer available.")
        return {"preset": preset}

    @app.post("/api/preview")
    def preview(data: ModelInput):
        argv = command(data.model_id, data.options)
        return {"argv": argv, "command": shlex.join(argv)}

    @app.post("/api/launch")
    def launch(data: Launch):
        # Preview and execution share the same argv, including generated defaults.
        return backend.runs.launch(
            *launch_args(data),
            data.expected_run_id,
            configuration=data.model_dump(
                include={"model_id", "options", "preset_id"}, exclude_unset=True
            ),
        )

    @app.post("/api/restore")
    def restore(data: Confirmation):
        return backend.runs.restore(
            data.expected_run_id,
            lambda saved: launch_args(LaunchConfiguration.model_validate(saved)),
        )

    @app.post("/api/stop")
    def stop(data: Confirmation):
        return backend.runs.stop(data.expected_run_id)

    @app.get("/api/logs")
    def logs():
        return {"lines": backend.runs.logs()}

    @app.get("/api/status")
    def status():
        return {
            "run": backend.runs.status(),
            "services": backend.services(),
            "gpu": backend.gpu(),
        }

    @app.post("/api/services/{service_id}/{action}")
    def service_action(service_id: str, action: str):
        return backend.control(service_id, action)

    if static_dir is not None:
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="ui")
    return app
