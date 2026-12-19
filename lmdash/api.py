"""One origin for the dashboard and its local control API."""

import shlex
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, Mapping, cast

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .adapters import LLAMA_CPP, model_entries
from .maya import MAYA
from .runtime_capabilities import Feature, FeatureName, RuntimeCapabilities, StarterAssetId
from .settings import PublicService, ReservationBusy
from .strata import STRATA

if TYPE_CHECKING:
    from .setup_dashboard import SetupDashboard
    from .windows_runtime import WindowsSetup


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ModelInput(Input):
    model_id: str = Field(min_length=1, max_length=128)
    options: dict[str, Any]
    engine: Literal['llama.cpp', 'strata', 'maya'] | None = None
    starter: bool = False
    starter_port: int | None = Field(default=None, ge=1024, le=65535)


class LaunchConfiguration(ModelInput):
    preset_id: str | None = Field(None, min_length=1, max_length=128)


class Launch(LaunchConfiguration):
    expected_run_id: str | None = Field(None, min_length=1, max_length=128)
    review_id: str | None = Field(None, pattern=r'^[0-9a-f]{64}$')


class Confirmation(Input):
    expected_run_id: str = Field(min_length=1, max_length=128)


class PresetOptions(Input):
    options: dict[str, Any]


class SavePreset(PresetOptions):
    name: str = Field(min_length=1, max_length=80)


class Add(Input):
    path: str = Field(min_length=1, max_length=4096)


class Folder(Add):
    review_id: str | None = Field(None, pattern='^[a-f0-9]{64}$')


class FindLlama(Input):
    path: str | None = Field(None, min_length=1, max_length=4096)


class UseLlama(Add):
    review_id: str = Field(pattern='^[a-f0-9]{64}$')


class LocalEngine(Folder):
    backend: Literal['cpu', 'vulkan']


class Remove(Input):
    model_ids: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(min_length=1)


class SetupPort(Input):
    port: int = Field(ge=1024, le=65535)


class SetupEngine(Input):
    candidate_id: str = Field(min_length=1, max_length=32)


class StarterDownload(Input):
    asset_ids: list[Annotated[str, Field(min_length=1, max_length=32)]] = Field(min_length=1, max_length=2)


class StarterCancel(Input):
    job_id: str = Field(min_length=32, max_length=32, pattern=r'^[a-f0-9]+$')


class StarterRecovery(Input):
    asset_id: StarterAssetId


class StarterTest(Input):
    expected_run_id: str = Field(pattern=r'^[0-9a-f]{32}$')
    expected_invocation_id: str = Field(pattern=r'^[0-9a-f]{32}$')


class WorkspaceDevice(Input):
    device_id: str = Field(pattern=r'^[0-9a-f]{64}$')


class ServiceAction(Input):
    expected_action_token: str | None = Field(None, min_length=1, max_length=128)


class FeatureUnavailable(RuntimeError):
    def __init__(self, issue: Feature):
        super().__init__(issue['detail'])
        self.reason = issue['reason']


def create_app(*, backend, port: int, static_dir: Path | None = None,
               setup: 'SetupDashboard | WindowsSetup | None' = None, deb: bool = False,
               web_assets: Mapping[str, tuple[bytes, str]] | None = None) -> FastAPI:
    app = FastAPI(title="LMDash", docs_url=None, redoc_url=None, openapi_url=None)
    capabilities: RuntimeCapabilities | None = getattr(backend, 'capabilities', None)
    windows = capabilities is not None and capabilities['platform'] == 'windows'

    def supports(feature: FeatureName) -> bool:
        return capabilities is None or capabilities[feature]['available']

    def require_feature(feature: FeatureName) -> None:
        if capabilities is not None and not capabilities[feature]['available']:
            raise FeatureUnavailable(capabilities[feature])

    def require_launch_path(data: ModelInput) -> None:
        require_feature('starter' if data.starter else 'model_launch')

    def gated(feature: FeatureName):
        if capabilities is None or capabilities[feature]['available']:
            return []
        issue = capabilities[feature]

        def unavailable():
            raise FeatureUnavailable(issue)

        return [Depends(unavailable)]

    def linux_only():
        if windows:
            raise FeatureUnavailable({'available': False, 'reason': 'linux_only',
                                      'detail': 'This setup action is only available on Linux.'})

    def with_capabilities(status: dict) -> dict:
        return status if capabilities is None else {**status, 'capabilities': capabilities}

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
        package_index = deb and request.url.path in ('/', '/index.html')

        response = await call_next(request)
        response.headers.update(
            {
                "X-Frame-Options": "DENY",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'",
            }
        )
        if request.url.path.startswith("/api/") or package_index:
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

    @app.exception_handler(FeatureUnavailable)
    async def unavailable_feature(_, exc):
        return JSONResponse({'detail': str(exc), 'reason': exc.reason}, 409)

    if supports('starter'):
        from .starter_assets import RejectedCachedAsset

        @app.exception_handler(RejectedCachedAsset)
        async def rejected_starter_asset(_, exc):
            return JSONResponse({'detail': str(exc), 'recovery': exc.hint}, 409)

    @app.exception_handler(OSError)
    async def machine_error(_, exc):
        return JSONResponse({"detail": f"Local operation failed: {exc}"}, 503)

    def source(model_id, *, restore=False):
        adapter = backend.engines.engine_for(model_id)
        if adapter is not None:
            for item in adapter.models():
                if item["id"] == model_id:
                    return adapter, item
            # A confirmed recovery of persisted configuration is not a new
            # library launch. Removing an entry must not break rollback.
            if restore and adapter.id == LLAMA_CPP and (item := backend.library.removed_model(model_id)) is not None:
                return adapter, item
        raise HTTPException(404, "Model is not in the library.")

    def gguf_source(model_id):
        adapter, item = source(model_id)
        if adapter.id != LLAMA_CPP:
            raise ValueError("Native engine profiles cannot be refreshed as GGUF library entries.")
        return adapter, item

    def command(data: ModelInput, *, restore=False, previous_port=None):
        model_id, options, engine = data.model_id, data.options, data.engine
        if not data.starter and 'starter_port' in data.model_fields_set:
            raise ValueError('starter_port is only available for the CPU starter.')
        adapter, item = source(model_id, restore=restore)
        if engine is not None and engine != adapter.id:
            raise ValueError('The selected launch target does not belong to the requested inference engine.')
        if data.starter:
            if adapter.id != LLAMA_CPP or options or getattr(data, 'preset_id', None) is not None:
                raise ValueError('The CPU starter accepts only its fixed engine and launch options.')
            starter_port = data.starter_port if data.starter_port is not None else previous_port
            spec = setup_controller().starter_spec(item, port=starter_port, restore=restore)
        else:
            if setup is not None and adapter.id == LLAMA_CPP and not windows:
                linux_setup().require_current_starter_engine()
            if restore and windows and adapter.id == LLAMA_CPP:
                spec = windows_setup().spec(item, options, restore=True)
            else:
                spec = adapter.spec(item, options)
            if spec.engine != adapter.id:
                raise RuntimeError('The reviewed engine does not match this launch target.')
        if spec.port == port:
            raise ValueError("Inference port cannot be the dashboard port.")
        if setup is not None and setup.integration_port_reserved(spec.port):
            raise ValueError('Inference port is reserved for an optional integration.')
        return spec

    def require_supervision(*, launch: bool = False):
        if supervisor := getattr(getattr(backend, 'runs', None), 'supervisor', None):
            supervisor.require(launch=launch)

    def setup_controller():
        if setup is None:
            raise HTTPException(404, 'Local setup is unavailable.')
        return setup

    def linux_setup() -> 'SetupDashboard':
        # The Linux-only routes have already been gated before dispatch.
        return cast('SetupDashboard', setup_controller())

    def windows_setup() -> 'WindowsSetup':
        if not windows:
            raise HTTPException(404, 'Windows workspace setup is unavailable.')
        require_feature('model_launch')
        return cast('WindowsSetup', setup_controller())

    @app.get('/api/setup/status')
    def setup_status():
        return with_capabilities(setup_controller().status())

    @app.post('/api/setup/recheck')
    def setup_recheck(_data: Input):
        return with_capabilities(setup_controller().recheck())

    @app.post('/api/setup/llama/find', dependencies=gated('model_launch'))
    def find_llama(data: FindLlama):
        return setup_controller().find_llama(data.path)

    @app.post('/api/setup/llama/use', dependencies=[Depends(linux_only), *gated('model_launch')])
    def use_llama(data: UseLlama):
        return with_capabilities(linux_setup().use_llama(data.path, data.review_id))

    @app.post('/api/setup/engine', dependencies=[Depends(linux_only), *gated('model_launch')])
    def setup_engine(data: SetupEngine):
        return linux_setup().register_engine(data.candidate_id)

    @app.post('/api/setup/starter/download', status_code=202, dependencies=gated('starter'))
    def starter_download(data: StarterDownload):
        return setup_controller().starter_access().start(data.asset_ids)

    @app.get('/api/setup/starter/job', dependencies=gated('starter'))
    def starter_job():
        return setup_controller().starter_access().job()

    @app.post('/api/setup/starter/cancel', dependencies=gated('starter'))
    def starter_cancel(data: StarterCancel):
        return setup_controller().starter_access().cancel(data.job_id)

    @app.post('/api/setup/starter/engine', dependencies=gated('starter'))
    def starter_engine(_data: Input):
        authorize = setup_controller().use_starter_engine
        return with_capabilities(backend.runs.setup_operation(authorize) if windows else authorize())

    @app.post('/api/setup/starter/model', dependencies=gated('starter'))
    def starter_model(_data: Input):
        return with_capabilities(setup_controller().add_starter_model())

    @app.post('/api/setup/workspace/gpu/download', status_code=202)
    def workspace_gpu_download(_data: Input):
        assets = windows_setup().gpu_access()
        return assets.start([assets.asset.id])

    @app.get('/api/setup/workspace/gpu/job')
    def workspace_gpu_job():
        return windows_setup().gpu_access().job()

    @app.post('/api/setup/workspace/gpu/cancel')
    def workspace_gpu_cancel(data: StarterCancel):
        return windows_setup().gpu_access().cancel(data.job_id)

    @app.post('/api/setup/workspace/gpu/recovery')
    def workspace_gpu_recovery(_data: Input):
        assets = windows_setup().gpu_access()
        location = assets.recovery_location(assets.asset.id)
        backend.runs.require_stopped_for_asset_recovery()
        return location

    @app.post('/api/setup/workspace/strata/verify')
    def verify_strata(_data: Input):
        controller = windows_setup()
        return with_capabilities(backend.runs.setup_operation(controller.verify_strata))

    @app.post('/api/setup/workspace/gpu/verify')
    def workspace_gpu_verify(_data: Input):
        return with_capabilities(backend.runs.setup_operation(windows_setup().verify_gpu))

    @app.post('/api/setup/workspace/gpu/device')
    def workspace_gpu_device(data: WorkspaceDevice):
        controller = windows_setup()
        return with_capabilities(backend.runs.setup_operation(lambda: controller.select_gpu(data.device_id)))

    @app.post('/api/setup/starter/recovery', dependencies=gated('starter'))
    def starter_recovery(data: StarterRecovery):
        location = setup_controller().starter_access().recovery_location(data.asset_id)
        backend.runs.require_stopped_for_asset_recovery()
        return location

    @app.post('/api/setup/starter/test', dependencies=gated('starter'))
    def starter_test(data: StarterTest):
        authorize = setup_controller().authorize_starter_test
        return {'response': backend.runs.test_starter(data.expected_run_id, data.expected_invocation_id, authorize)}

    @app.post('/api/setup/test-connection', dependencies=gated('observe'))
    def setup_test_connection(data: SetupPort):
        return setup_controller().test_connection(data.port)

    @app.post('/api/setup/connect', dependencies=gated('observe'))
    def setup_connect(data: SetupPort):
        return setup_controller().connect(data.port)

    @app.post('/api/setup/integrations/{service_id}/test', dependencies=gated('integrations'))
    def setup_test_integration(service_id: PublicService, data: SetupPort):
        return setup_controller().integration(service_id, data.port, save=False)

    @app.post('/api/setup/integrations/{service_id}/connect', dependencies=gated('integrations'))
    def setup_connect_integration(service_id: PublicService, data: SetupPort):
        return setup_controller().integration(service_id, data.port, save=True)

    @app.post('/api/setup/integrations/{service_id}/disconnect', dependencies=gated('integrations'))
    def disconnect_integration(service_id: PublicService, data: SetupPort):
        if not windows:
            raise HTTPException(404, 'Use local setup to remove the connection.')
        return setup_controller().connections.disconnect(service_id, data.port)

    @app.post('/api/setup/disconnect', dependencies=gated('observe'))
    def disconnect_server(data: SetupPort):
        if not windows:
            raise HTTPException(404, 'Use local setup to remove the connection.')
        return setup_controller().connections.disconnect('llm', data.port)

    @app.post('/api/setup/workspace/local', dependencies=gated('model_launch'))
    def local_engine(data: LocalEngine):
        controller = windows_setup()
        return backend.runs.setup_operation(lambda: controller.local_engine(data.backend, data.path, data.review_id))

    @app.post('/api/setup/folder', dependencies=gated('scan'))
    def setup_folder(data: Folder):
        if not windows:
            raise HTTPException(404, 'Use local setup to change the model folder.')
        return backend.runs.setup_operation(lambda: setup_controller().folder(data.path, data.review_id))

    @app.get("/api/library")
    def library():
        models, engines = backend.engines.library()
        root = backend.library.root if windows else backend.root
        return {
            # Group under the guards, but never publish private profile file roles.
            "models": [{k: v for k, v in model.items() if k not in ('weights', 'companions')}
                       if windows and model.get('engine', LLAMA_CPP) != LLAMA_CPP else model for model in models],
            "model_entries": model_entries(models, engines, guarded=windows),
            "root": str(root) if root is not None else None,
            "engine": engines[LLAMA_CPP],
            "engines": engines,
        }

    @app.post("/api/library/scan", dependencies=gated('scan'))
    def scan():
        result = backend.runs.setup_operation(setup_controller().scan) if windows else backend.library.scan()
        if setup is not None:
            setup.indexed_models_changed()
        return {"result": result}

    @app.post("/api/library/add")
    def add(data: Add):
        model = backend.library.add(data.path)
        if setup is not None:
            setup.indexed_models_changed()
        return {"model": model}

    @app.post('/api/library/remove')
    def remove(data: Remove):
        model_ids = list(dict.fromkeys(data.model_ids))
        if not backend.library.remove(model_ids):
            raise HTTPException(404, 'One or more GGUF entries are no longer in the library.')
        if setup is not None:
            setup.indexed_models_changed()
        return {'removed': model_ids}

    @app.post("/api/library/{model_id}/refresh")
    def refresh_model(model_id: str):
        _, item = gguf_source(model_id)
        try:
            model = backend.library.recheck(item['path'], model_id)
        except ValueError as exc:
            if item.get('file_issue') in ('missing', 'unreadable'):
                raise ValueError(item['error']) from exc
            raise
        if model is None:
            raise HTTPException(404, 'The selected GGUF entry is no longer in the library.')
        if setup is not None:
            setup.indexed_models_changed()
        return {"model": model}

    @app.post("/api/library/{entry_id}/strata-check", dependencies=[Depends(linux_only), *gated('model_launch')])
    def check_strata(entry_id: str):
        models, engines = backend.engines.library()
        entry = next((row for row in model_entries(models, engines) if row['id'] == entry_id), None)
        if entry is None:
            raise HTTPException(404, 'The selected model is no longer in the library.')
        if not engines.get(STRATA, {}).get('available'):
            raise ValueError('The Strata CLI is unavailable. Check the installation and refresh the library.')
        if not (path := entry.get('gguf_path')):
            raise ValueError('The selected model has no single local GGUF for this Strata check.')
        return backend.engines.engines[STRATA].check_gguf(path)

    @app.get("/api/presets/{model_id}", dependencies=gated('presets'))
    def presets(model_id: str):
        source(model_id)
        return {"presets": backend.library.presets(model_id)}

    def save_options(model_id, options):
        if windows and getattr(backend.engines.engine_for(model_id), 'id', None) == LLAMA_CPP:
            from .engine import validate_model_options, windows_workspace_options

            _, model = gguf_source(model_id)
            if not model['available']:
                raise ValueError('Recheck the model file before saving a preset.')
            options = windows_workspace_options(options, backend.library.default_port, model=model)
            validate_model_options(model, options)
            if setup is not None and setup.integration_port_reserved(options['port']):
                raise ValueError('Inference port is reserved for an optional integration.')
            if options['port'] == port:
                raise ValueError('Inference port cannot be the dashboard port.')
            # The catalog validates types/defaults without verifying or invoking an engine.
            return options
        spec = command(ModelInput(model_id=model_id, options=options))
        if spec.engine in (STRATA, MAYA):
            return {key: value for key, value in options.items() if key != 'revision'}
        return options

    @app.post("/api/presets/{model_id}", dependencies=gated('presets'))
    def save(model_id: str, data: SavePreset):
        options = save_options(model_id, data.options)
        if not data.name.strip():
            raise ValueError("Give the preset a name.")
        return {
            "preset": backend.library.save_preset(
                model_id, data.name.strip(), options, create_only=True
            )
        }

    @app.post("/api/presets/{model_id}/{preset_id}", dependencies=gated('presets'))
    def update_preset(model_id: str, preset_id: str, data: PresetOptions):
        options = save_options(model_id, data.options)
        preset = backend.library.update_preset(model_id, preset_id, options)
        if preset is None:
            raise HTTPException(404, "The selected preset is no longer available.")
        return {"preset": preset}

    @app.post("/api/preview")
    def preview(data: ModelInput):
        require_launch_path(data)
        spec = command(data)
        if windows:
            return {"argv": spec.argv, "command_format": "argv", "engine": spec.engine, "port": spec.port,
                    "model_name": spec.model_name, "settings": spec.settings, "working_directory": str(spec.cwd),
                    **({'review_id': spec.review_id} if spec.review_id is not None else {})}
        exact = shlex.join(spec.argv)
        if spec.cwd is not None:
            exact = f"cd {shlex.quote(str(spec.cwd))} && {exact}"
        result = {"argv": spec.argv, "command": exact, "engine": spec.engine,
                  "port": spec.port, "model_name": spec.model_name, "settings": spec.settings}
        if spec.cwd is not None:
            result["working_directory"] = str(spec.cwd)
        return result

    @app.post("/api/launch")
    def launch(data: Launch):
        require_launch_path(data)
        require_supervision(launch=True)
        if data.starter and data.expected_run_id is not None:
            raise ValueError('Stop the current run before starting the CPU starter.')
        # Preview and execution share the same argv, including generated defaults.
        spec = command(data)
        if windows and not data.starter:
            if not spec.review_id or data.review_id != spec.review_id:
                raise RuntimeError('The exact workspace preview is missing or stale. Review the launch again.')
        elif 'review_id' in data.model_fields_set:
            raise ValueError('review_id is only available for Windows workspace launch.')
        return backend.runs.launch(
            spec.argv, spec.model_name, spec.port,
            data.expected_run_id,
            engine=spec.engine,
            identity=spec.model_name,
            configuration=data.model_dump(
                include={"model_id", "options", "preset_id", "engine", "starter", "starter_port"}, exclude_unset=True
            ),
            **({"cwd": spec.cwd} if spec.cwd is not None else {}),
            **({"before_claim": spec.before_claim} if spec.before_claim is not None else {}),
            **({"workspace_spec": spec} if spec.hold is not None else {}),
        )

    @app.post("/api/restore", dependencies=gated('model_launch'))
    def restore(data: Confirmation):
        require_supervision(launch=True)
        def build(saved, previous_port):
            saved = LaunchConfiguration.model_validate(saved)
            adapter = backend.engines.engine_for(saved.model_id)
            if not saved.starter and adapter is not None and adapter.id in (LLAMA_CPP, STRATA) and 'port' not in saved.options:
                # An omitted option inherited the launch-time default, not today's.
                saved.options['port'] = previous_port
            return command(saved, restore=True, previous_port=previous_port)
        return backend.runs.restore(
            data.expected_run_id,
            build,
        )

    @app.post("/api/stop")
    def stop(data: Confirmation):
        if not supports('starter'):
            require_feature('model_launch')
        require_supervision()
        return backend.runs.stop(data.expected_run_id)

    @app.get("/api/logs", dependencies=gated('model_launch'))
    def logs():
        return {"lines": backend.runs.logs()}

    @app.get("/api/status")
    def status():
        try:
            rows = backend.services() if supports('integrations') else []
        except ReservationBusy:
            rows, services_status = None, 'busy'
        except OSError:
            rows, services_status = None, 'unavailable'
        else:
            services_status = 'unavailable' if rows is None else 'ready'
        rows = rows or []
        run = backend.runs.status()
        result = {
            "run": run,
            "services": rows,
            "services_status": services_status,
            "gpu": (backend.gpu(run.get('device')) if windows else backend.gpu()) if supports('telemetry') else None,
            "ram": backend.ram() if supports('telemetry') and hasattr(backend, 'ram') else None,
        }
        if windows and setup is not None:
            result['workspace'] = cast('WindowsSetup', setup).workspace_status()
        if supervisor := getattr(backend.runs, 'supervisor', None):
            result["supervisor"] = supervisor.describe()
            if not supervisor.available:
                result["services"] = [{**row, "actions": []} for row in rows]
        if setup is not None and supports('observe'):
            controller = setup_controller()
            observation = result['observation'] = controller.observation()
            # Keep the raw run and its launch guards unchanged. Only reconcile an
            # unowned collision on the exact port of the saved, matched listener.
            if (not windows and observation and observation['state'] == 'reachable' and run.get('state') == 'conflict'
                    and run.get('managed') is False and run.get('run_id') is None
                    and run.get('port') == observation['port'] and controller.observation_matches_listener(observation)):
                result['observed_runtime'] = True
        return with_capabilities(result)

    @app.post("/api/services/{service_id}/{action}", dependencies=gated('integrations'))
    def service_action(service_id: str, action: str, data: ServiceAction):
        require_supervision()
        if windows:
            result = setup_controller().service_control(service_id, action, data.expected_action_token)
            if result is not None:
                return result
            raise FeatureUnavailable({'available': False, 'reason': 'observe_only',
                                      'detail': 'This connection has no managed controls.'})
        if backend.control is None:
            raise HTTPException(404, "No service controls configured.")
        if setup is not None:
            return linux_setup().service_control(service_id, action, data.expected_action_token)
        if data.expected_action_token is not None:
            raise RuntimeError('The integration changed. Refresh status before confirming again.')
        return backend.control(service_id, action)

    if web_assets is not None:
        @app.api_route('/{path:path}', methods=['GET', 'HEAD'], include_in_schema=False)
        def package_file(request: Request, path: str):
            asset = web_assets.get(path or 'index.html')
            if asset is None:
                raise HTTPException(404)
            body, mime = asset
            return Response(body if request.method == 'GET' else b'', media_type=mime,
                            headers={'Content-Length': str(len(body))})
    elif static_dir is not None:
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="ui")
    return app
