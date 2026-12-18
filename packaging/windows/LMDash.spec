# This spec runs from a private Git blob snapshot, not the repository working tree.
from pathlib import Path

from PyInstaller.utils.hooks import copy_metadata

root = Path(SPECPATH).parents[1]
ui = root / 'web/dist'
datas = [(str(file), file.parent.relative_to(root).as_posix()) for file in sorted(ui.rglob('*')) if file.is_file()]
datas.extend([
    (str(root / 'windows-build.json'), '.'),
    (str(root / 'notices'), 'notices'),
])
datas += copy_metadata('opentelemetry-api')

excluded = {
    'lmdash.__main__', 'lmdash._legacy_higgs', 'lmdash._listener_metadata', 'lmdash.install_user',
    'lmdash.locks', 'lmdash.package_desktop', 'lmdash.runs', 'lmdash.services',
    'lmdash.setup', 'lmdash.setup_dashboard', 'lmdash.supervisor',
    'lmdash.telemetry', 'fcntl',
}
analysis = Analysis(
    [str(Path(SPECPATH) / 'launcher.py')],
    pathex=[str(root)],
    datas=datas,
    hiddenimports=[
        # Runtime-selected by the narrow launcher. No optional HTTP/WS/loop backends.
        'uvicorn.lifespan.on',
        'uvicorn.loops.asyncio',
        'uvicorn.protocols.http.h11_impl',
        'pydantic_core._pydantic_core',
        'anyio._backends._asyncio',
        'opentelemetry.context.contextvars_context',
    ],
    excludes=[*excluded, 'pip', 'pkg_resources', 'setuptools', 'pytest', 'tkinter'],
)
# Verify the resolved module graph, not only the configured exclusions.
modules = {name for name, _, _ in analysis.pure}
required = {
    'lmdash.integration_metadata', 'lmdash.windows_runtime', 'lmdash.windows_profile', 'lmdash.windows_tray',
    'lmdash.windows_process', 'lmdash.windows_vulkan', 'lmdash.windows_starter_assets', 'lmdash.windows_workspace_assets',
    'lmdash.windows_telemetry', 'lmdash.windows_observation', 'lmdash.windows_services',
    'lmdash.windows_maya', 'lmdash.windows_strata',
}
if required - modules or excluded & modules:
    raise ValueError(f'Unexpected frozen modules: missing {sorted(required - modules)}, forbidden {sorted(excluded & modules)}')
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz, analysis.scripts, [],
    exclude_binaries=True,
    name='LMDash',
    console=False,
    debug=False,
    upx=False,
    contents_directory='_internal',
)
coll = COLLECT(exe, analysis.binaries, analysis.datas, name='LMDash', upx=False)